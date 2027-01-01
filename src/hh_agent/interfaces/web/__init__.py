"""Модульная реализация интерфейса локальной панели управления hh-agent."""

from .jd_ingest import (
    _HH_VAC_URL_RE as _HH_VAC_URL_RE,
)
from .jd_ingest import (
    _RESUME_EXTS as _RESUME_EXTS,
)
from .jd_ingest import (
    _build_jd_vacancy as _build_jd_vacancy,
)
from .jd_ingest import (
    _clarification as _clarification,
)
from .jd_ingest import (
    _match_application_bundle_route as _match_application_bundle_route,
)
from .jd_ingest import (
    _match_ats_verify_route as _match_ats_verify_route,
)
from .jd_ingest import (
    _match_resume_export_route as _match_resume_export_route,
)
from .runtime import (
    _ALLOWED_OUTCOMES as _ALLOWED_OUTCOMES,
)
from .runtime import (
    _MAX_FEED_UPLOAD_BYTES as _MAX_FEED_UPLOAD_BYTES,
)
from .runtime import (
    _MAX_WEB_FEED_PROCESS as _MAX_WEB_FEED_PROCESS,
)
from .runtime import (
    _DashboardRuntime as _DashboardRuntime,
)
from .runtime import (
    _json_default as _json_default,
)
from .runtime import (
    _resolve_fixture_path as _resolve_fixture_path,
)
from .ui_assets import (
    _CSP_HEADER as _CSP_HEADER,
)
from .ui_assets import (
    _DASHBOARD_CSS as _DASHBOARD_CSS,
)
from .ui_assets import (
    _DASHBOARD_JS as _DASHBOARD_JS,
)
from .ui_assets import (
    _render_dashboard_html as _render_dashboard_html,
)
