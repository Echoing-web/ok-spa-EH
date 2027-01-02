"""Room, door, and renew timing telemetry helpers for HotelEngine."""
from __future__ import annotations

from src.hotel.config import HotelRoomDetail


class HotelTimingMixin:
    def _timing_now(self):
        try:
            return float(self.clock())
        except Exception:
            return None

    def _timing_pause_door(self, now):
        active = self._room_timing_active
        if active is not None and active["door_started"] is not None:
            active["door"] += max(0.0, now - active["door_started"])
            active["door_started"] = None

    def _timing_pause_renew(self, now):
        active = self._room_timing_active
        if active is not None and active["renew_started"] is not None:
            active["renew"] += max(0.0, now - active["renew_started"])
            active["renew_started"] = None

    def _timing_start_door(self, now=None):
        if now is None:
            now = self._timing_now()
        active = self._room_timing_active
        if active is None or now is None:
            return
        active["door_seen"] = True
        if active["door_started"] is None:
            active["door_started"] = now

    def _timing_start_renew(self, now=None):
        if now is None:
            now = self._timing_now()
        active = self._room_timing_active
        if active is None or now is None:
            return
        active["renew_seen"] = True
        if active["renew_started"] is None:
            active["renew_started"] = now

    def _timing_row(self, active, now):
        if now is None:
            now = active["started"]
        door = active["door"]
        if active["door_started"] is not None:
            door += max(0.0, now - active["door_started"])
        renew = active["renew"]
        if active["renew_started"] is not None:
            renew += max(0.0, now - active["renew_started"])
        return HotelRoomDetail(
            progress=active["progress"],
            seconds=round(max(0.0, now - active["started"]), 3),
            door_seconds=round(door, 3) if active["door_seen"] else None,
            renew_seconds=round(renew, 3) if active["renew_seen"] else None,
            stamina=active.get("stamina"),
        )

    def _timing_start_room(self, room):
        now = self._timing_now()
        active = self._room_timing_active
        if active is not None and tuple(active["progress"]) == tuple(room):
            return
        if active is not None:
            self._timing_pause_door(now)
            self._timing_pause_renew(now)
            self._room_timing_history.append(self._timing_row(active, now))
            self._room_timing_active = None
        if now is None:
            return
        self._room_timing_active = {
            "progress": tuple(room),
            "started": now,
            "door_started": None,
            "door": 0.0,
            "door_seen": False,
            "renew_started": None,
            "renew": 0.0,
            "renew_seen": False,
            "stamina": 0,
        }

    def _timing_details(self):
        now = self._timing_now()
        rows = [
            item if isinstance(item, HotelRoomDetail) else HotelRoomDetail(
                progress=item["progress"], seconds=item.get("seconds"),
                door_seconds=item.get("door_seconds"),
                renew_seconds=item.get("renew_seconds"),
                stamina=item.get("stamina"),
            )
            for item in self._room_timing_history
        ]
        if self._room_timing_active is not None:
            rows.append(self._timing_row(self._room_timing_active, now))
        return tuple(rows)
