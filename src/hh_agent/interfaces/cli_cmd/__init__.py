"""Модульная реализация подкоманд CLI hh-agent."""

from .common import (
    DEFAULT_DB_PATH as DEFAULT_DB_PATH,
)
from .common import (
    DEFAULT_DEMO_DB_PATH as DEFAULT_DEMO_DB_PATH,
)
from .common import (
    DEFAULT_POLICY_PATH as DEFAULT_POLICY_PATH,
)
from .common import (
    DEFAULT_PROFILE_PATH as DEFAULT_PROFILE_PATH,
)
from .common import (
    FIXTURE_TIME as FIXTURE_TIME,
)
from .common import (
    LOCAL_POLICY_PATH as LOCAL_POLICY_PATH,
)
from .common import (
    LOCAL_PROFILE_PATH as LOCAL_PROFILE_PATH,
)
from .parser import build_parser as build_parser
