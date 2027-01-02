"""Architectural boundary and modularity guardrails for src/hotel/."""
from __future__ import annotations

import ast
import pathlib
import unittest
from unittest.mock import patch

import src.hotel.engine as hotel_engine
from src.hotel.cards import HotelCardMixin
from src.hotel.config import cfg, engine_attr
from src.hotel.engine import HotelAction, HotelEngine, HotelResult, HotelRoomDetail
from src.hotel.quota import HotelQuotaMixin
from src.hotel.recovery import HotelRecoveryMixin
from src.hotel.timing import HotelTimingMixin
from src.hotel.walk import HotelWalkMixin


HOTEL_DIR = pathlib.Path(__file__).resolve().parents[1] / "src" / "hotel"
DECOUPLED_MODULES = (
    "config.py",
    "timing.py",
    "recovery.py",
    "quota.py",
    "walk.py",
    "cards.py",
)


class TestHotelArchitecture(unittest.TestCase):
    def test_engine_composes_all_domain_mixins_and_exports_public_types(self):
        for mixin in (
            HotelTimingMixin,
            HotelRecoveryMixin,
            HotelQuotaMixin,
            HotelWalkMixin,
            HotelCardMixin,
        ):
            self.assertTrue(issubclass(HotelEngine, mixin), f"HotelEngine must inherit {mixin.__name__}")
        self.assertIsNotNone(HotelResult)
        self.assertIsNotNone(HotelRoomDetail)
        self.assertIsNotNone(HotelAction)

    def test_decoupled_hotel_modules_have_zero_imports_from_engine(self):
        for fname in DECOUPLED_MODULES:
            path = HOTEL_DIR / fname
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(
                        "hotel.engine",
                        node.module,
                        f"{fname} must not import from src.hotel.engine (circular dependency)",
                    )
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(
                            "hotel.engine",
                            alias.name,
                            f"{fname} must not import src.hotel.engine (circular dependency)",
                        )

    def test_cfg_and_engine_attr_honor_runtime_monkeypatching_on_engine(self):
        orig = hotel_engine.SEARCH_RECOVERY_TIMEOUT_SECONDS
        with patch.object(hotel_engine, "SEARCH_RECOVERY_TIMEOUT_SECONDS", 1.25):
            self.assertEqual(cfg("SEARCH_RECOVERY_TIMEOUT_SECONDS"), 1.25)
        self.assertEqual(cfg("SEARCH_RECOVERY_TIMEOUT_SECONDS"), orig)

        sentinel = object()
        fallback = object()
        with patch.object(hotel_engine, "turn_view", sentinel):
            self.assertIs(engine_attr("turn_view", fallback), sentinel)
        self.assertIs(engine_attr("nonexistent_helper_xyz", fallback), fallback)

    def test_mixins_and_engine_have_zero_method_collisions_in_mro(self):
        classes = (
            HotelEngine,
            HotelTimingMixin,
            HotelRecoveryMixin,
            HotelQuotaMixin,
            HotelWalkMixin,
            HotelCardMixin,
        )
        seen: dict[str, str] = {}
        for cls in classes:
            for name, obj in cls.__dict__.items():
                if name.startswith("__") and name.endswith("__"):
                    continue
                if callable(obj) or isinstance(obj, (staticmethod, classmethod, property)):
                    self.assertNotIn(
                        name,
                        seen,
                        f"MRO collision: {cls.__name__}.{name} shadows {seen.get(name)}.{name}",
                    )
                    seen[name] = cls.__name__

    def test_engine_line_count_stays_below_monolith_budget(self):
        line_count = len((HOTEL_DIR / "engine.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(
            line_count,
            3000,
            f"src/hotel/engine.py grew back to {line_count} lines; keep domain flows in dedicated mixins",
        )


if __name__ == "__main__":
    unittest.main()
