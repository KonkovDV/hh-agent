"""Верификатор собранного сайта GitHub Pages (`_site/`).

    python scripts/verify_site.py _site

Проверяет без внешних зависимостей:
1. Наличие всех обязательных файлов, `.nojekyll`, `robots.txt`, `sitemap.xml` и `demo/*`.
2. Отсутствие незаменённых плейсхолдеров `{{` и inline `<script>` во всех HTML-файлах.
3. Наличие строгого CSP `<meta http-equiv="Content-Security-Policy">` на `index.html`, `en.html` и `404.html`.
4. Разрешимость всех локальных ссылок `href`/`src` и `#anchor` внутри `_site/`.
5. Валидность всех `*.json` и отсутствие ПДн фикстуры в `demo/a2a-agent-card.json`.
"""

from __future__ import annotations

import json
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

BASE_PREFIX = "/hh-agent/"
REQUIRED_FILES = (
    "index.html",
    "en.html",
    "try.html",
    "try.js",
    "demo/offers.json",
    "demo/search-lab.json",
    "demo/training.json",
    "404.html",
    ".nojekyll",
    "robots.txt",
    "sitemap.xml",
    "styles.css",
    "app.js",
    "evidence-summary.json",
    "assets/icon.svg",
    "assets/og-card.svg",
    "demo/resume-ats.html",
    "demo/kanban-board.html",
    "demo/hh-twin-fintech.json",
    "demo/hh-twin-bio.json",
    "demo/a2a-agent-card.json",
    "demo/career-os.json",
    "demo/audit.sarif.json",
    "demo/strategy-sim.json",
    "demo/holdout-eval.json",
    "demo/oversight-log.json",
    "demo/readiness-2027.json",
    "demo/monetization-plan.json",
)
FORBIDDEN_A2A_PII = (
    "a.smirnov@example.ru",
    "123-45-67",
    "@alex_smirnov_dev",
    "Алексей Смирнов",
)


class _PageInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.referenced_ids: set[str] = set()
        self.duplicates: set[str] = set()
        self.links: list[str] = []
        self.has_csp = False
        self.inline_scripts = 0
        self._in_script_no_src = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if attr_map.get("id"):
            if attr_map["id"] in self.ids:
                self.duplicates.add(attr_map["id"])
            self.ids.add(attr_map["id"])
        for key in ("aria-controls", "aria-labelledby", "aria-describedby", "for"):
            self.referenced_ids.update(attr_map.get(key, "").split())
        if tag.lower() == "meta" and attr_map.get("http-equiv", "").lower() == "content-security-policy":
            content = attr_map.get("content", "")
            if "default-src 'none'" in content and "script-src 'self'" in content:
                self.has_csp = True
        if tag.lower() == "script":
            src = attr_map.get("src", "").strip()
            if src:
                self.links.append(src)
            else:
                self._in_script_no_src = True
                self.inline_scripts += 1
        elif tag.lower() in {"a", "link"} and attr_map.get("href"):
            self.links.append(attr_map["href"])
        elif tag.lower() == "img" and attr_map.get("src"):
            self.links.append(attr_map["src"])

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script":
            self._in_script_no_src = False


def verify_site(site_dir: Path) -> list[str]:
    errors: list[str] = []
    root = site_dir.resolve()
    if not root.is_dir():
        return [f"Каталог сайта не найден: {root}"]

    for rel in REQUIRED_FILES:
        if not (root / rel).is_file():
            errors.append(f"Отсутствует обязательный файл: {rel}")

    for html_path in sorted(root.rglob("*.html")):
        rel_html = html_path.relative_to(root).as_posix()
        raw = html_path.read_text(encoding="utf-8")
        if "{{" in raw:
            errors.append(f"{rel_html}: найден незаменённый плейсхолдер '{{{{'")
        parser = _PageInspector()
        parser.feed(raw)
        if rel_html in {"index.html", "en.html", "try.html"}:
            for key in sorted(parser.duplicates):
                errors.append(f"{rel_html}: повторяется id={key}")
            for key in sorted(parser.referenced_ids - parser.ids):
                errors.append(f"{rel_html}: не найден элемент id={key}")
        if parser.inline_scripts > 0:
            errors.append(f"{rel_html}: найден inline <script> ({parser.inline_scripts})")
        if rel_html in {"index.html", "en.html", "try.html", "404.html"} and not parser.has_csp:
            errors.append(f"{rel_html}: отсутствует строгий Content-Security-Policy <meta>")

        for href in parser.links:
            if href.startswith(("http://", "https://", "mailto:", "data:")):
                continue
            parsed = urlsplit(href)
            if parsed.scheme:
                errors.append(f"{rel_html}: запрещённая схема в ссылке {href}")
                continue
            path_part = parsed.path
            frag = parsed.fragment
            if not path_part:
                if frag and frag not in parser.ids:
                    errors.append(f"{rel_html}: битый якорь #{frag}")
                continue
            if path_part.startswith(BASE_PREFIX):
                target_rel = path_part[len(BASE_PREFIX) :]
                target = (root / (target_rel or "index.html")).resolve()
            elif path_part.startswith("/"):
                errors.append(f"{rel_html}: корневая ссылка вне {BASE_PREFIX}: {href}")
                continue
            else:
                target = (html_path.parent / path_part).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                errors.append(f"{rel_html}: ссылка выходит за пределы _site: {href}")
                continue
            if not target.exists():
                errors.append(f"{rel_html}: битая локальная ссылка {href}")

    for json_path in sorted(root.rglob("*.json")):
        rel_json = json_path.relative_to(root).as_posix()
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            if rel_json == "evidence-summary.json":
                scripts_dir = str(Path(__file__).resolve().parent)
                if scripts_dir not in sys.path:
                    sys.path.insert(0, scripts_dir)
                from check_skill_budget import check_all_skills

                checked = check_all_skills()
                expected = {
                    item["skill"]: {"SKILL.md": item["sha256"], **{r["path"]: r["sha256"] for r in item["references"]}}
                    for item in checked["skills"] if item["ok"]
                }
                if not checked["ok"] or not expected or not isinstance(payload, dict) or payload.get("skill_sha256") != expected:
                    errors.append("evidence-summary.json: не совпадают SHA-256 навыков")
        except json.JSONDecodeError as exc:
            errors.append(f"{rel_json}: невалидный JSON ({exc})")

    for rel_zero_pii in (
        "demo/a2a-agent-card.json",
        "demo/career-os.json",
        "demo/holdout-eval.json",
        "demo/oversight-log.json",
        "demo/readiness-2027.json",
        "demo/monetization-plan.json",
    ):
        zpath = root / rel_zero_pii
        if zpath.is_file():
            ztext = zpath.read_text(encoding="utf-8")
            for token in FORBIDDEN_A2A_PII:
                if token in ztext:
                    errors.append(f"{rel_zero_pii}: обнаружены ПДн ({token})")

    return errors


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:] if argv is None else argv
    target = Path(args[0] if args else "_site")
    errors = verify_site(target)
    if errors:
        sys.stderr.write("Ошибки verify_site:\n" + "\n".join(f"- {e}" for e in errors) + "\n")
        return 1
    print(f"VERIFY_SITE OK: {target.resolve()} прошёл все проверки (CSP, ссылки, JSON, Zero-PII)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
