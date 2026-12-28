"""Загрузка .env, RuntimeSettings, фабрика LLM, bootstrap и Zero-Fabrication импорт резюме."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import tomllib
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hh_agent import __version__
from hh_agent.application.nlp_guard import extract_positive_tech_terms
from hh_agent.application.scoring import KNOWN_TECH_TERMS, SYNONYM_MAP
from hh_agent.domain.errors import DraftChangedError
from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    EvidenceFact,
    ExperienceVariant,
    ResumeSlot,
    VerificationLevel,
)
from hh_agent.domain.ports import LLMProviderPort
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider, OpenAICompatibleLLMProvider

_ENV_LINE_RE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_YEARS_RE = re.compile(
    r"(?im)^[ \t#*•-]*(?:(?:общий\s+)?(?:опыт(?:\s+работы)?|стаж(?:\s+работы)?)|(?:total\s+)?experience)"
    r"[ \t*:—–-]*(\d{1,2}(?:[.,]\d+)?)\s*(?:лет|года?|years?|yrs?)\b"
)
_CITY_LINE_RE = re.compile(r"(?:город|city|локация|location|проживает)\s*[:\-—]?\s*([А-Яа-яЁёA-Za-z\- ]{2,40})", re.IGNORECASE)
_SALARY_LINE_RE = re.compile(
    r"(?:желаемая\s+зарплата|ожидания\s+по\s+зп|зарплата)\s*[:\-—]?\s*(\d{2,3}[\s_]?\d{3})",
    re.IGNORECASE,
)
_MAX_DOCX_XML_BYTES = 10 * 1024 * 1024
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_TG_RE = re.compile(r"@[A-Za-z0-9_]{4,32}")
_PHONE_RE = re.compile(r"\+?\d[\d\s()\-]{8,20}\d")


def parse_dotenv_lines(text: str) -> list[tuple[str, str]]:
    """Разбирает строки `.env` (с поддержкой `export ` и кавычек) без побочных эффектов."""
    entries: list[tuple[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _ENV_LINE_RE.match(line)
        if not match:
            continue
        key, val = match.group(1), match.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        entries.append((key, val))
    return entries


def load_dotenv_file(path: str | Path = ".env") -> list[str]:
    """Загружает KEY=VALUE из `.env` в `os.environ` (не перезаписывает уже заданные переменные).

    Возвращает только имена загруженных ключей (значения секретов не возвращаются).
    """
    env_path = Path(path)
    if not env_path.is_file():
        return []
    loaded: list[str] = []
    for key, val in parse_dotenv_lines(env_path.read_text(encoding="utf-8-sig", errors="ignore")):
        if key not in os.environ:
            os.environ[key] = val
            loaded.append(key)
    return loaded


@dataclass(frozen=True)
class RuntimeSettings:
    hh_access_token: str | None = None
    hh_client_id: str = ""
    hh_client_secret: str = ""
    hh_oauth_redirect_uri: str = "http://127.0.0.1:8787/api/hh/oauth/callback"
    hh_token_path: str = "outputs/hh_oauth_token.json"
    hh_user_agent: str = f"hh-agent/{__version__} (contact: local-user@example.invalid)"
    hh_db_path: str = "outputs/hh_agent.db"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_model: str = "llama3"
    llm_executor_model: str | None = None
    llm_planner_model: str | None = None
    llm_deep_model: str | None = None
    llm_api_key: str = ""
    llm_timeout_sec: int = 30
    llm_max_retries: int = 2
    llm_reasoning_effort: str | None = None
    llm_explicitly_configured: bool = False
    tg_enabled: bool = False
    tg_bot_token: str = ""
    tg_admin_chat_id: str = ""
    tg_admin_user_id: str = ""


def load_runtime_settings(policy_path: str | Path | None = None) -> RuntimeSettings:
    """Читает `[llm]`, `[telegram]`, `[hh]` из TOML-политики с переопределением из окружения."""
    llm_cfg: dict[str, Any] = {}
    tg_cfg: dict[str, Any] = {}
    hh_cfg: dict[str, Any] = {}
    if policy_path is not None:
        p = Path(policy_path)
        if p.is_file() and p.suffix.lower() == ".toml":
            raw = tomllib.loads(p.read_text(encoding="utf-8"))
            llm_cfg = dict(raw.get("llm") or {})
            tg_cfg = dict(raw.get("telegram") or {})
            hh_cfg = dict(raw.get("hh") or {})

    llm_api_key_env = str(llm_cfg.get("api_key_env", "LLM_API_KEY"))
    llm_api_key = os.environ.get(llm_api_key_env, "").strip()
    env_base_url = os.environ.get("LLM_BASE_URL", "").strip()
    llm_base_url = env_base_url or str(llm_cfg.get("base_url", "http://localhost:11434/v1"))
    llm_model = os.environ.get("LLM_MODEL", "").strip() or str(llm_cfg.get("model", "llama3"))
    llm_executor = os.environ.get("LLM_EXECUTOR_MODEL", "").strip() or str(llm_cfg.get("executor_model", "")).strip() or None
    llm_planner = os.environ.get("LLM_PLANNER_MODEL", "").strip() or str(llm_cfg.get("planner_model", "")).strip() or None
    llm_deep = os.environ.get("LLM_DEEP_MODEL", "").strip() or str(llm_cfg.get("deep_model", "")).strip() or None
    llm_effort_raw = os.environ.get("LLM_REASONING_EFFORT", "").strip() or str(llm_cfg.get("reasoning_effort", "")).strip()
    llm_reasoning_effort = llm_effort_raw or None

    tg_token_env = str(tg_cfg.get("bot_token_env", "TG_BOT_TOKEN"))
    tg_chat_env = str(tg_cfg.get("admin_chat_id_env", "TG_ADMIN_CHAT_ID"))
    tg_user_env = str(tg_cfg.get("admin_user_id_env", "TG_ADMIN_USER_ID"))
    tg_token = os.environ.get(tg_token_env, "").strip()
    tg_chat = os.environ.get(tg_chat_env, "").strip()
    tg_user = os.environ.get(tg_user_env, "").strip()
    tg_enabled = bool(tg_cfg.get("enabled", False)) or bool(tg_token and tg_chat)

    hh_token = os.environ.get("HH_ACCESS_TOKEN", "").strip() or None
    hh_client_id = os.environ.get("HH_CLIENT_ID", "").strip()
    hh_client_secret = os.environ.get("HH_CLIENT_SECRET", "").strip()
    hh_redirect = os.environ.get(
        "HH_OAUTH_REDIRECT_URI",
        str(hh_cfg.get("oauth_redirect_uri", "http://127.0.0.1:8787/api/hh/oauth/callback")),
    ).strip()
    hh_token_path = os.environ.get(
        "HH_TOKEN_FILE",
        str(hh_cfg.get("token_path", "outputs/hh_oauth_token.json")),
    ).strip()
    hh_ua = str(hh_cfg.get("user_agent", f"hh-agent/{__version__} (contact: local-user@example.invalid)"))
    hh_db = os.environ.get("HH_AGENT_DB", "").strip() or str(hh_cfg.get("db_path", "outputs/hh_agent.db"))

    return RuntimeSettings(
        hh_access_token=hh_token,
        hh_client_id=hh_client_id,
        hh_client_secret=hh_client_secret,
        hh_oauth_redirect_uri=hh_redirect,
        hh_token_path=hh_token_path,
        hh_user_agent=hh_ua,
        hh_db_path=hh_db,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
        llm_executor_model=llm_executor,
        llm_planner_model=llm_planner,
        llm_deep_model=llm_deep,
        llm_api_key=llm_api_key,
        llm_timeout_sec=int(llm_cfg.get("timeout_sec", 30)),
        llm_max_retries=int(llm_cfg.get("max_retries", 2)),
        llm_reasoning_effort=llm_reasoning_effort,
        llm_explicitly_configured=bool(llm_api_key or env_base_url),
        tg_enabled=tg_enabled,
        tg_bot_token=tg_token,
        tg_admin_chat_id=tg_chat,
        tg_admin_user_id=tg_user,
    )


def build_llm_provider(
    policy: ApplicationPolicy,
    settings: RuntimeSettings,
    *,
    cache_repo: Any | None = None,
    provider_mode: str = "auto",
) -> LLMProviderPort:
    """Создаёт LLM-провайдера с безопасным fallback на `LocalHeuristicLLMProvider`."""
    mode = provider_mode.strip().lower()
    if mode == "heuristic":
        return LocalHeuristicLLMProvider()
    if mode == "openai_compat" or (mode == "auto" and settings.llm_explicitly_configured):
        return OpenAICompatibleLLMProvider(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            timeout=settings.llm_timeout_sec,
            max_retries=settings.llm_max_retries,
            allow_private_url=policy.allow_private_llm_url,
            ru_cloud_only=policy.ru_cloud_only,
            cache_repo=cache_repo,
            reasoning_effort=settings.llm_reasoning_effort,
            executor_model=settings.llm_executor_model,
            planner_model=settings.llm_planner_model,
            deep_model=settings.llm_deep_model,
        )
    return LocalHeuristicLLMProvider()


def bootstrap_workspace(root: str | Path = ".", *, force: bool = False) -> dict[str, str]:
    """Инициализирует локальные gitignored-файлы рабочего режима без перезаписи данных пользователя."""
    base = Path(root).resolve()
    outputs_dir = base / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    private_dir = base / "data" / "private"
    private_dir.mkdir(parents=True, exist_ok=True)

    status: dict[str, str] = {"outputs_dir": str(outputs_dir)}
    pairs = (
        ("policy", base / "config" / "config.example.toml", base / "config" / "config.local.toml"),
        ("profile", base / "data" / "fixtures" / "candidate_profile.example.json", private_dir / "candidate_profile.json"),
        ("env", base / ".env.example", base / ".env"),
    )
    for key, src, dst in pairs:
        if dst.exists() and not force:
            status[key] = f"kept:{dst}"
            continue
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            if key == "env":
                raw_env = dst.read_text(encoding="utf-8-sig", errors="ignore")
                if re.search(r"(?m)^HH_AGENT_MCP_TOKEN=\s*$", raw_env):
                    gen_tok = secrets.token_urlsafe(32)
                    raw_env = re.sub(
                        r"(?m)^HH_AGENT_MCP_TOKEN=\s*$",
                        f"HH_AGENT_MCP_TOKEN={gen_tok}",
                        raw_env,
                        count=1,
                    )
                    dst.write_text(raw_env, encoding="utf-8", newline="\n")
                    if os.name != "nt":
                        os.chmod(dst, 0o600)
            status[key] = f"created:{dst}"
        else:
            status[key] = f"missing_template:{src}"
    return status


def _extract_known_skills(text: str) -> tuple[str, ...]:
    return tuple(sorted(extract_positive_tech_terms(text, KNOWN_TECH_TERMS, SYNONYM_MAP))[:25])


def _import_from_hh_json(data: dict[str, Any], *, candidate_id: str) -> CandidateProfile:
    first = str(data.get("first_name") or "").strip()
    last = str(data.get("last_name") or "").strip()
    full_name = f"{first} {last}".strip() or str(data.get("full_name") or "Кандидат")
    title = str(data.get("title") or "Специалист").strip()
    area_obj = data.get("area")
    city = str((area_obj.get("name") if isinstance(area_obj, dict) else area_obj) or "").strip()

    skills_raw = data.get("skill_set") or data.get("key_skills") or []
    skills = tuple(
        str(item.get("name") if isinstance(item, dict) else item).strip()
        for item in skills_raw
        if str(item.get("name") if isinstance(item, dict) else item).strip()
    )[:25]

    roles_raw = data.get("professional_roles") or []
    prof_role = (
        str(roles_raw[0].get("name", "")) if roles_raw and isinstance(roles_raw[0], dict) else str(data.get("professional_role") or title)
    )
    salary_obj = data.get("salary")
    desired_salary: int | None = None
    if isinstance(salary_obj, dict) and salary_obj.get("amount"):
        desired_salary = int(salary_obj["amount"])

    total_months = int(data.get("total_experience", {}).get("months", 0)) if isinstance(data.get("total_experience"), dict) else 0
    variants: list[ExperienceVariant] = []
    facts: list[EvidenceFact] = []
    for idx, exp in enumerate(data.get("experience") or [], start=1):
        if not isinstance(exp, dict):
            continue
        vid = f"exp_imp_{idx}"
        company = str(exp.get("company") or "").strip()
        pos = str(exp.get("position") or "").strip()
        start = str(exp.get("start") or "")
        end = str(exp["end"]) if exp.get("end") else None
        variants.append(
            ExperienceVariant(
                variant_id=vid,
                company=company,
                role_title=pos,
                version_label="imported",
                start_date=start,
                end_date=end,
                is_own_project=False,
            )
        )
        desc = str(exp.get("description") or "").strip()
        bullets = [ln.strip(" -•*\t") for ln in desc.splitlines() if len(ln.strip(" -•*\t")) >= 20]
        if not bullets and desc:
            bullets = [desc]
        for b_idx, claim in enumerate(bullets[:8], start=1):
            facts.append(
                EvidenceFact(
                    fact_id=f"fact_imp_{idx}_{b_idx}",
                    experience_variant_id=vid,
                    category="experience",
                    exact_claim=claim,
                    personal_role="",
                    skills=_extract_known_skills(claim),
                    years_of_experience=0.0,
                    verification_status=VerificationLevel.SELF_DECLARED,
                )
            )

    slot = ResumeSlot(
        resume_id="res_imported_main",
        title=title,
        professional_role=prof_role or title,
        visible_to_all=True,
        experience_variant_ids=tuple(v.variant_id for v in variants),
        key_skills=skills,
        work_format="",
        desired_salary_rub=desired_salary,
        updated_at=datetime.now(UTC),
    )

    email = ""
    phone = ""
    telegram = ""
    for contact in data.get("contact") or []:
        if not isinstance(contact, dict):
            continue
        ctype = str((contact.get("type") or {}).get("id") or "").lower()
        val = contact.get("value")
        if ctype == "email" and isinstance(val, str):
            email = val
        elif ctype in {"cell", "phone"} and isinstance(val, dict):
            phone = str(val.get("formatted") or "")
        elif ctype == "telegram" and isinstance(val, str):
            telegram = val

    return CandidateProfile(
        candidate_id=candidate_id,
        full_name=full_name,
        email=email,
        phone=phone,
        telegram=telegram,
        city=city,
        metro="",
        education="",
        total_years_experience=round(total_months / 12.0, 1) if total_months else 0.0,
        gosuslugi_verified=False,
        verified_skills=(),
        experience_variants=tuple(variants),
        resume_slots=(slot,),
        evidence_facts=tuple(facts),
    )


def import_resume_text_to_profile(
    raw_text: str,
    *,
    fmt: str = "auto",
    candidate_id: str = "cand_local_001",
) -> CandidateProfile:
    """Zero-Fabrication импорт резюме из текста (hh.ru JSON или Markdown/TXT) в `CandidateProfile`."""
    raw = raw_text.strip()
    if not raw:
        raise ValueError("Текст резюме пуст")
    chosen = fmt.strip().lower()
    if chosen not in {"json", "auto", "text", "md", "markdown", "txt"}:
        raise ValueError("Выберите hh.ru JSON или текст")
    if chosen == "json" or (chosen == "auto" and raw.startswith("{")):
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON-файл резюме должен содержать объект")
        if "resume_slots" in data or "evidence_facts" in data:
            raise ValueError("Импорт ожидает исходное резюме hh.ru. Файл профиля откройте через --profile.")
        if not any(data.get(key) for key in ("title", "experience", "skill_set", "key_skills", "professional_roles")):
            raise ValueError("В резюме hh.ru не найдены должность, опыт или навыки")
        for key in ("experience", "contact", "professional_roles", "skill_set", "key_skills"):
            if data.get(key) is not None and not isinstance(data[key], list):
                raise ValueError(f"В резюме hh.ru поле {key} должно быть списком")
        try:
            return _import_from_hh_json(data, candidate_id=candidate_id)
        except (TypeError, ValueError, AttributeError, OverflowError) as exc:
            raise ValueError("Проверьте структуру и числовые поля резюме hh.ru") from exc

    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    title = "Специалист"
    full_name = "Кандидат"
    if lines:
        head = lines[0].lstrip("#").strip()
        if "—" in head:
            left, right = [p.strip() for p in head.split("—", 1)]
            full_name = left or full_name
            title = right or title
        else:
            title = head[:80] or title

    city_match = _CITY_LINE_RE.search(raw)
    city = city_match.group(1).strip() if city_match else ""
    years_match = _YEARS_RE.search(raw)
    years = float(years_match.group(1).replace(",", ".")) if years_match else 0.0
    salary_match = _SALARY_LINE_RE.search(raw)
    desired_salary = (
        int(re.sub(r"[\s_]", "", salary_match.group(1))) if salary_match else None
    )
    email_match = _EMAIL_RE.search(raw)
    phone_match = _PHONE_RE.search(raw)
    tg_match = _TG_RE.search(raw)
    if tg_match and email_match and tg_match.group(0) in email_match.group(0):
        tg_val = ""
    else:
        tg_val = tg_match.group(0) if tg_match else ""

    skills = _extract_known_skills(raw)
    bullets = [
        ln.lstrip("-•*").strip()
        for ln in lines
        if ln.startswith(("-", "•", "*")) and len(ln.lstrip("-•*").strip()) >= 18
    ]
    if not bullets:
        bullets = [ln for ln in lines[1:] if len(ln) >= 25][:12]
    # Контакты и строки анкеты не должны превращаться в примеры опыта.
    bullets = [
        ln for ln in bullets
        if not any(rx.match(ln) for rx in (_CITY_LINE_RE, _YEARS_RE, _SALARY_LINE_RE))
        and not any(rx.search(ln) for rx in (_EMAIL_RE, _PHONE_RE, _TG_RE))
    ]

    education_lines = [
        line.lstrip("-•* ").strip() for line in lines[1:]
        if re.search(r"\bвысш(?:ее|его|им|ем)\s+(?:\w+\s+)?образовани\w*\b", line, re.I)
        and not any(rx.search(line) for rx in (_EMAIL_RE, _PHONE_RE, _TG_RE))
    ]
    bullets = list(dict.fromkeys([*bullets, *education_lines]))

    variant = ExperienceVariant(
        variant_id="exp_imp_1",
        company="",
        role_title="",
        version_label="imported",
        start_date="",
        end_date=None,
        is_own_project=False,
    )
    facts = tuple(
        EvidenceFact(
            fact_id=f"fact_imp_{idx}",
            experience_variant_id=variant.variant_id,
            category="education" if claim in education_lines else "experience",
            exact_claim=claim,
            personal_role="",
            skills=_extract_known_skills(claim),
            years_of_experience=0.0,
            verification_status=VerificationLevel.SELF_DECLARED,
        )
        for idx, claim in enumerate(bullets[:20], start=1)
    )
    slot = ResumeSlot(
        resume_id="res_imported_main",
        title=title,
        professional_role=title,
        visible_to_all=True,
        experience_variant_ids=(variant.variant_id,) if facts else (),
        key_skills=skills,
        work_format="",
        desired_salary_rub=desired_salary,
        updated_at=datetime.now(UTC),
    )
    return CandidateProfile(
        candidate_id=candidate_id,
        full_name=full_name,
        email=email_match.group(0) if email_match else "",
        phone=phone_match.group(0).strip() if phone_match else "",
        telegram=tg_val,
        city=city,
        metro="",
        education="\n".join(education_lines[:3]),
        total_years_experience=years,
        gosuslugi_verified=False,
        verified_skills=(),
        experience_variants=(variant,) if facts else (),
        resume_slots=(slot,),
        evidence_facts=facts,
    )


def extract_docx_text(source_path: str | Path) -> str:
    """Извлекает текст из `.docx` (Word, экспорт hh.ru) чистым Python stdlib с лимитом от zip-bomb."""
    with zipfile.ZipFile(source_path, "r") as zf:
        info = zf.getinfo("word/document.xml")
        if info.file_size > _MAX_DOCX_XML_BYTES:
            raise ValueError("DOCX word/document.xml превышает лимит безопасности 10 МБ")
        raw_xml = zf.read(info)
        if len(raw_xml) > _MAX_DOCX_XML_BYTES:
            raise ValueError("DOCX word/document.xml превышает лимит безопасности 10 МБ")
    root = ET.fromstring(raw_xml)
    paragraphs: list[str] = []
    for elem in root.iter():
        if elem.tag.endswith("}p"):
            runs = [node.text for node in elem.iter() if node.tag.endswith("}t") and node.text]
            line = "".join(runs).strip()
            if line:
                paragraphs.append(line)
    return "\n".join(paragraphs)


def import_resume_to_profile(
    source_path: str | Path,
    *,
    candidate_id: str = "cand_local_001",
) -> CandidateProfile:
    """Zero-Fabrication импорт резюме из файла (hh.ru JSON / DOCX / Markdown / TXT) в `CandidateProfile`."""
    path = Path(source_path)
    suffix = path.suffix.lower()
    if suffix == ".docx":
        raw = extract_docx_text(path)
        return import_resume_text_to_profile(raw, fmt="text", candidate_id=candidate_id)
    raw = path.read_text(encoding="utf-8-sig")
    fmt = "json" if suffix == ".json" else "text"
    return import_resume_text_to_profile(raw, fmt=fmt, candidate_id=candidate_id)


def file_revision(path: str | Path) -> str | None:
    """Отсутствующий файл отличается от пустого. Остальные ошибки чтения прерывают импорт."""
    try:
        with Path(path).open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except FileNotFoundError:
        return None


_SNAPSHOT_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z_[0-9a-f]{12}$")


def _snapshot_dir(profile_path: Path) -> Path:
    return profile_path.parent / f".{profile_path.stem}_snapshots"


def _write_snapshot_bytes(target: Path, raw: bytes, *, max_snapshots: int = 10) -> dict[str, Any]:
    digest = hashlib.sha256(raw).hexdigest()
    snap_dir = _snapshot_dir(target)
    snap_dir.mkdir(parents=True, exist_ok=True)
    existing = list_profile_snapshots(target)
    if existing and existing[0]["sha256"] == digest:
        return existing[0]
    now_dt = datetime.now(UTC)
    snap_id = f"{now_dt.strftime('%Y%m%dT%H%M%SZ')}_{digest[:12]}"
    snap_path = snap_dir / f"{snap_id}.json"
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".snap-", dir=snap_dir, delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, snap_path)
        if os.name != "nt":
            os.chmod(snap_path, 0o600)
    except Exception:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise
    all_snaps = sorted(snap_dir.glob("*.json"), reverse=True)
    for stale in all_snaps[max(1, max_snapshots) :]:
        stale.unlink(missing_ok=True)
    return {
        "snapshot_id": snap_id,
        "created_at": now_dt.isoformat(),
        "sha256": digest,
        "bytes": len(raw),
    }


def save_profile_snapshot(profile_path: str | Path, *, max_snapshots: int = 10) -> dict[str, Any] | None:
    """Сохраняет версионный снимок существующего файла профиля перед заменой."""
    target = Path(profile_path)
    if not target.is_file():
        return None
    return _write_snapshot_bytes(target, target.read_bytes(), max_snapshots=max_snapshots)


def list_profile_snapshots(profile_path: str | Path) -> list[dict[str, Any]]:
    """Возвращает список версионных снимков профиля от новых к старым (без ПДн)."""
    target = Path(profile_path)
    snap_dir = _snapshot_dir(target)
    if not snap_dir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(snap_dir.glob("*.json"), reverse=True):
        snap_id = path.stem
        if not _SNAPSHOT_ID_RE.fullmatch(snap_id):
            continue
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        stamp = snap_id.split("_", 1)[0]
        created_at = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).isoformat()
        items.append(
            {
                "snapshot_id": snap_id,
                "created_at": created_at,
                "sha256": digest,
                "bytes": len(raw),
            }
        )
    return items


def rollback_profile_snapshot(
    profile_path: str | Path,
    snapshot_id: str,
    *,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """Атомарно восстанавливает профиль из указанного снимка, сохраняя снимок текущей версии."""
    if not _SNAPSHOT_ID_RE.fullmatch(snapshot_id.strip()):
        raise ValueError(f"Некорректный идентификатор снимка: {snapshot_id!r}")
    target = Path(profile_path)
    snap_path = (_snapshot_dir(target) / f"{snapshot_id.strip()}.json").resolve()
    if not snap_path.is_relative_to(_snapshot_dir(target).resolve()) or not snap_path.is_file():
        raise FileNotFoundError(f"Снимок профиля не найден: {snapshot_id}")

    # Проверяем валидность снимка до записи.
    from hh_agent.infrastructure.loaders import load_candidate_profile

    restored_profile = load_candidate_profile(snap_path)
    raw = snap_path.read_bytes()
    if expected_revision is not None and file_revision(target) != expected_revision:
        raise DraftChangedError("Файл профиля изменился. Повторите проверку перед откатом.")
    if target.is_file():
        save_profile_snapshot(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".profile-rb-", dir=target.parent, delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except Exception:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise
    return {
        "restored_snapshot_id": snapshot_id.strip(),
        "revision": hashlib.sha256(raw).hexdigest(),
        "slots_count": len(restored_profile.resume_slots),
        "facts_count": len(restored_profile.evidence_facts),
    }


def save_profile_json(
    profile: CandidateProfile,
    out_path: str | Path,
    *,
    expected_revision: str | None = None,
    keep_snapshot: bool = True,
) -> Path:
    """Создаёт новый файл или заменяет указанную ревизию профиля."""
    payload = {
        "candidate_id": profile.candidate_id,
        "full_name": profile.full_name,
        "email": profile.email,
        "phone": profile.phone,
        "telegram": profile.telegram,
        "city": profile.city,
        "metro": profile.metro,
        "education": profile.education,
        "total_years_experience": profile.total_years_experience,
        "gosuslugi_verified": profile.gosuslugi_verified,
        "verified_skills": [
            {"skill": vs.skill, "source": vs.source.value} for vs in profile.verified_skills
        ],
        "experience_variants": [
            {
                "variant_id": v.variant_id,
                "company": v.company,
                "role_title": v.role_title,
                "version_label": v.version_label,
                "start_date": v.start_date,
                "end_date": v.end_date,
                "is_own_project": v.is_own_project,
            }
            for v in profile.experience_variants
        ],
        "resume_slots": [
            {
                "resume_id": s.resume_id,
                "title": s.title,
                "professional_role": s.professional_role,
                "visible_to_all": s.visible_to_all,
                "experience_variant_ids": list(s.experience_variant_ids),
                "key_skills": list(s.key_skills),
                "work_format": s.work_format,
                "desired_salary_rub": s.desired_salary_rub,
                "updated_at": s.updated_at.isoformat(),
            }
            for s in profile.resume_slots
        ],
        "evidence_facts": [
            {
                "fact_id": f.fact_id,
                "experience_variant_id": f.experience_variant_id,
                "category": f.category,
                "exact_claim": f.exact_claim,
                "personal_role": f.personal_role,
                "skills": list(f.skills),
                "years_of_experience": f.years_of_experience,
                "verification_status": f.verification_status.value,
            }
            for f in profile.evidence_facts
        ],
    }
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    # Файл рядом с назначением позволяет заменить его за одну операцию, в том числе в Docker.
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=".profile-", dir=target.parent, delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        if file_revision(target) != expected_revision:
            raise DraftChangedError("Файл профиля изменился. Повторите сравнение перед заменой.")
        previous_bytes = target.read_bytes() if (keep_snapshot and target.is_file()) else None
        os.replace(temporary, target)
        if previous_bytes is not None:
            _write_snapshot_bytes(target, previous_bytes)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target
