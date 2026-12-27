"""MAA shop policy port for the Hilbert Hotel free-flow task.

Behaviour and scoring constants are ported from MaaSilverPalace ``b31053a``:
``internal/domain/hilbert/runner.go:310-335`` (shop control flow),
``internal/domain/hilbert/strategy.go:153-189`` (scoring), and
``internal/domain/hilbert/strategy.go:97-121`` (carry detection).
This module only decides and sends the same actions; it never reads a price,
balance, ticket count or budget.

The 19 upstream avatar PNGs are stored byte-for-byte under
``assets/hotel/avatars/<char>/<variant>.png``.  Their provenance and license
are recorded in ``assets/hotel/avatars/README.md``; ``AVATAR_MANIFEST`` keeps
the upstream SHA-256 values for verification.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import math
from pathlib import Path
import re
import unicodedata

import cv2
import numpy as np


# ---- MAA layout, mapped from 1280x720 to the local 1920x1080 reference ----
MAA_REFERENCE_SIZE = (1280, 720)
HOTEL_REFERENCE_SIZE = (1920, 1080)
_MAA_BUY_BUTTON = (1105, 658)
_MAA_DESC_BOX = (920, 95, 340, 250)  # x, y, width, height


def _maay(value: int) -> int:
    """Match MAA MapPoint's round-half-away-from-zero to 1920x1080."""
    return int(math.floor(value * 1.5 + 0.5))


# The pinned MAA revision only lists the first two courtesy and three catalyst
# columns.  The live 1920x1080 shop (logs/ok_templates/74.png) has seven and
# four respectively; these are the centres of those visible cards.  Keep the
# same per-slot policy for every column instead of stopping after the old
# prefix.
COURTESY_SLOTS = (
    (120, 570), (295, 570), (470, 570), (645, 570),
    (817, 570), (991, 570), (1166, 570),
)
CATALYST_SLOTS = ((119, 293), (294, 293), (468, 293), (643, 293))
BUY_BUTTON = (_maay(_MAA_BUY_BUTTON[0]), _maay(_MAA_BUY_BUTTON[1]))
SHOP_DESC_BOX = (
    _maay(_MAA_DESC_BOX[0]),
    _maay(_MAA_DESC_BOX[1]),
    _maay(_MAA_DESC_BOX[0]) + _maay(_MAA_DESC_BOX[2]),
    _maay(_MAA_DESC_BOX[1]) + _maay(_MAA_DESC_BOX[3]),
)
# MAA handleShopModal uses interruptible sleeps 350/350/500/700 ms.
AFTER_SLOT_SECONDS = 0.35
AFTER_BUY_SECONDS = 0.50
AFTER_EXIT_SECONDS = 0.70
BUY_THRESHOLD = 32


# ---- data/locales/terms.json: hilbert catalyst weights and element terms ----
# Kept in the original maps; iteration below sorts locales and terms exactly
# like MAA's slices.Sorted(maps.Keys(...)).
CATALYST_WEIGHTS = {
    "zh_cn": {
        "暴击": 26, "攻击力": 22, "降低目标": 22, "易伤": 20, "高频": 16,
        "伤害加成": 16, "普攻": 14, "真伤": 14, "直伤": 12, "绝技": 12,
        "奇袭": 10, "恢复": 8, "生存": 6, "招待券": 6,
    },
    "en_us": {
        "crit": 26, "attack": 22, "reduce": 22, "vulnerable": 20,
        "dmgbonus": 16, "damage": 14, "basic": 14, "truedamage": 14,
        "ultimate": 12, "ambush": 10, "heal": 8, "survive": 6, "ticket": 6,
    },
}
ELEMENT_TERMS = {
    "ignis": {"zh_cn": ["燃烧"], "en_us": ["Ignis", "Burn"]},
    "glacies": {"zh_cn": ["凝结"], "en_us": ["Glacies", "Frost"]},
    "fulmen": {"zh_cn": ["电激"], "en_us": ["Fulmen", "Shock"]},
    "gravitas": {"zh_cn": ["重力"], "en_us": ["Gravitas", "Gravity"]},
    "radiatio": {"zh_cn": ["辐射"], "en_us": ["Radiatio", "Radiation"]},
    "alba": {"zh_cn": ["纯化"], "en_us": ["Alba", "Purify"]},
    "ferrugo": {"zh_cn": ["腐化"], "en_us": ["Ferrugo", "Corrupt"]},
}


@dataclass(frozen=True)
class CharacterSynergy:
    id: str
    element: str
    role: str
    carry_priority: int


# data/characters/profiles.json characters[].combat relevant fields.
CHARACTER_SYNERGIES = {
    "ashley": CharacterSynergy("ashley", "ignis", "carry", 98),
    "alf": CharacterSynergy("alf", "ignis", "carry", 80),
    "feys": CharacterSynergy("feys", "gravitas", "sustain", 20),
    "susan": CharacterSynergy("susan", "gravitas", "support", 30),
    "bentham": CharacterSynergy("bentham", "glacies", "carry", 78),
    "cordelia": CharacterSynergy("cordelia", "ignis", "breaker", 60),
    "lorin": CharacterSynergy("lorin", "fulmen", "breaker", 58),
    "gratia": CharacterSynergy("gratia", "glacies", "sustain", 20),
    "cynthia_ii": CharacterSynergy("cynthia_ii", "alba", "support", 35),
    "tinsley": CharacterSynergy("tinsley", "alba", "breaker", 68),
    "rex": CharacterSynergy("rex", "fulmen", "carry", 92),
    "firtho": CharacterSynergy("firtho", "radiatio", "sustain", 18),
    "grimm": CharacterSynergy("grimm", "fulmen", "support", 32),
    "argos": CharacterSynergy("argos", "glacies", "support", 30),
    "captain_kaboom": CharacterSynergy("captain_kaboom", "radiatio", "breaker", 56),
    "skink": CharacterSynergy("skink", "radiatio", "support", 28),
    "gucia": CharacterSynergy("gucia", "alba", "support", 28),
    "detective": CharacterSynergy("detective", "gravitas", "carry", 88),
    "morgane": CharacterSynergy("morgane", "ferrugo", "support", 35),
}
FALLBACK_SYNERGY = CharacterSynergy("", "ignis", "", 0)


@dataclass(frozen=True)
class CardEval:
    index: int
    score: int
    is_upgrade: bool
    rarity: str
    text: str


_LV_UPGRADE = re.compile(r"lv\s*\d\s*[>→]\s*lv\s*\d", re.IGNORECASE)


def normalize_text(text: str) -> str:
    """Go vision.NormalizeText: drop unicode spaces/punctuation and lowercase."""
    if not isinstance(text, str):
        return ""
    return "".join(
        ch.lower() for ch in text
        if not ch.isspace() and not unicodedata.category(ch).startswith("P")
    )


def all_locale_terms(key: str) -> tuple[str, ...]:
    """Go platform.AllLocaleTerms: common first, then sorted locales, deduped."""
    by_locale = ELEMENT_TERMS.get(key.removeprefix("hilbert.element."))
    if not by_locale:
        return ()
    seen: set[str] = set()
    out: list[str] = []
    for locale in ("common", *sorted(by_locale)):
        for item in by_locale.get(locale, ()):
            if item and item not in seen:
                seen.add(item)
                out.append(item)
    return tuple(out)


def contains_any_normalized(text: str, terms) -> bool:
    normalized = normalize_text(text)
    if not normalized:
        return False
    for term in terms:
        needle = normalize_text(term)
        if needle and needle in normalized:
            return True
    return False


def score_card_text(
    index: int,
    text: str,
    rarity: str,
    carry: CharacterSynergy,
    is_catalyst: bool,
) -> CardEval:
    """Exact port of MAA ``scoreCardText`` (strategy.go:153-189)."""
    score = {"gold": 48, "purple": 24}.get(rarity, 8)
    normalized = normalize_text(text)
    is_upgrade = bool(
        _LV_UPGRADE.search(text) or "2/3" in text or "3/3" in text
    )
    if is_catalyst and is_upgrade:
        score += 65
    if carry.element:
        if contains_any_normalized(text, all_locale_terms(f"hilbert.element.{carry.element}")):
            score += 28
    seen_weight_term: set[str] = set()
    for locale in sorted(CATALYST_WEIGHTS):
        weights = CATALYST_WEIGHTS[locale]
        for term in sorted(weights):
            normalized_term = normalize_text(term)
            if not normalized_term or normalized_term in seen_weight_term:
                continue
            if term in text or normalized_term in normalized:
                seen_weight_term.add(normalized_term)
                score += weights[term]
    return CardEval(index, score, is_upgrade, rarity, text)


# ---- vision.AvatarMatcher port (internal/vision/avatar.go) ----
AVATAR_SIZE = 64
AVATAR_MASK_RAD_FRAC = 0.72
AVATAR_THRESHOLD = 0.48
AVATAR_DIR = Path(__file__).resolve().parents[2] / "assets" / "hotel" / "avatars"
_SHIFTS = (-4, -2, 0, 2, 4)
_RADIAL_CIRCLES = ((130, 533, 25), (81, 608, 21), (151, 657, 21), (198, 592, 21))


@dataclass(frozen=True)
class AvatarMatch:
    char_id: str = ""
    variant: str = ""
    score: float = 0.0
    ncc: float = 0.0
    hsv: float = 0.0
    hit: bool = False


@dataclass(frozen=True)
class SquadPlan:
    slots: tuple[AvatarMatch, ...]
    active_char_id: str = ""
    main_dps_slot: int = 1
    main_dps_char_id: str = ""


@dataclass(frozen=True)
class _AvatarTemplate:
    char_id: str
    variant: str
    gray: np.ndarray
    hsv: np.ndarray


def _build_circle_mask_idx() -> np.ndarray:
    half = AVATAR_SIZE * 0.5
    radius_sq = (AVATAR_MASK_RAD_FRAC * half) ** 2
    points = []
    for y in range(AVATAR_SIZE):
        dy = y + 0.5 - half
        for x in range(AVATAR_SIZE):
            dx = x + 0.5 - half
            if dx * dx + dy * dy <= radius_sq:
                points.append((x, y))
    return np.asarray(points, dtype=np.int32)


_MASK_IDX = _build_circle_mask_idx()


def _normalize_vector(vector: np.ndarray) -> np.ndarray:
    if vector.size == 0:
        return vector
    vector = np.asarray(vector, dtype=np.float32)
    mean = np.float32(np.sum(vector, dtype=np.float32) / np.float32(vector.size))
    vector = vector - mean
    sq = float(np.sum(vector.astype(np.float64) ** 2))
    norm = np.float32(math.sqrt(sq))
    if norm > 1e-6:
        vector = vector / norm
    return vector.astype(np.float32, copy=False)


def _extract_features(image: np.ndarray, cx: float, cy: float, radius: float):
    """Circular masked grayscale NCC vector + 18x8 HSV histogram (BGR input)."""
    height, width = image.shape[:2]
    gray = np.zeros(_MASK_IDX.shape[0], dtype=np.float32)
    hist = np.zeros(144, dtype=np.float32)
    if width <= 0 or height <= 0 or radius <= 0:
        return gray, hist
    x0, y0, span = cx - radius, cy - radius, 2.0 * radius
    sx = x0 + (_MASK_IDX[:, 0].astype(np.float64) + 0.5) * span / AVATAR_SIZE - 0.5
    sy = y0 + (_MASK_IDX[:, 1].astype(np.float64) + 0.5) * span / AVATAR_SIZE - 0.5
    sx = np.clip(sx, 0, width - 1)
    sy = np.clip(sy, 0, height - 1)
    x_lo = sx.astype(np.int32)
    y_lo = sy.astype(np.int32)
    x_hi = np.minimum(x_lo + 1, width - 1)
    y_hi = np.minimum(y_lo + 1, height - 1)
    fx = sx - x_lo
    fy = sy - y_lo
    w00, w10 = (1 - fx) * (1 - fy), fx * (1 - fy)
    w01, w11 = (1 - fx) * fy, fx * fy
    sampled = []
    # Go's RGBA sample reads R,G,B; local frames and OpenCV decodes are BGR.
    for channel in (2, 1, 0):
        value = (
            w00 * image[y_lo, x_lo, channel]
            + w10 * image[y_lo, x_hi, channel]
            + w01 * image[y_hi, x_lo, channel]
            + w11 * image[y_hi, x_hi, channel]
        )
        sampled.append(np.floor(value + 0.5).astype(np.uint8))
    r, g, b = sampled
    gray = (0.299 * r + 0.587 * g + 0.114 * b).astype(np.float32)

    rf, gf, bf = r.astype(np.float64), g.astype(np.float64), b.astype(np.float64)
    c_max = np.maximum(np.maximum(rf, gf), bf)
    c_min = np.minimum(np.minimum(rf, gf), bf)
    delta = c_max - c_min
    hue = np.zeros_like(rf)
    nonzero = delta > 0
    safe_delta = np.where(nonzero, delta, 1.0)
    is_r = nonzero & (c_max == rf)
    is_g = nonzero & ~is_r & (c_max == gf)
    is_b = nonzero & ~is_r & ~is_g
    hue[is_r] = 30.0 * np.mod((gf[is_r] - bf[is_r]) / safe_delta[is_r] + 6.0, 6.0)
    hue[is_g] = 30.0 * ((bf[is_g] - rf[is_g]) / safe_delta[is_g] + 2.0)
    hue[is_b] = 30.0 * ((rf[is_b] - gf[is_b]) / safe_delta[is_b] + 4.0)
    saturation = np.where(c_max > 0, (delta / np.where(c_max > 0, c_max, 1.0)) * 255.0, 0.0)
    hv = np.floor(hue + 0.5).astype(np.int64)
    sv = np.floor(saturation + 0.5).astype(np.int64)
    bins = np.minimum(hv * 18 // 181, 17) * 8 + np.minimum(sv * 8 // 256, 7)
    hist += np.bincount(bins, minlength=144).astype(np.float32)
    gray = _normalize_vector(gray)
    hist = _normalize_vector(hist)
    return gray, hist


def _decode_template(char_id: str, variant: str, png: bytes) -> _AvatarTemplate:
    encoded = np.frombuffer(png, dtype=np.uint8)
    decoded = cv2.imdecode(encoded, cv2.IMREAD_UNCHANGED)
    if decoded is None or decoded.size == 0:
        raise ValueError("invalid avatar PNG")
    if decoded.ndim == 2:
        image = cv2.cvtColor(decoded, cv2.COLOR_GRAY2BGR)
    elif decoded.shape[2] == 4:
        image = np.ascontiguousarray(decoded[:, :, :3])
    elif decoded.shape[2] == 3:
        image = np.ascontiguousarray(decoded)
    else:
        raise ValueError("unsupported avatar PNG layout")
    height, width = image.shape[:2]
    gray, hist = _extract_features(
        image, width * 0.5, height * 0.5, min(width, height) * 0.5,
    )
    return _AvatarTemplate(char_id, variant, gray, hist)


@lru_cache(maxsize=1)
def load_avatar_matcher(avatars_dir: str | Path | None = None) -> tuple[_AvatarTemplate, ...]:
    """Load ``<avatars_dir>/<char>/*.png`` exactly like MAA ``LoadAvatarMatcher``.

    A missing/unreadable root raises.  A PNG that cannot be read or decoded is
    skipped; if no usable template remains, raise so ``resolve_carry`` applies
    the upstream slot-one/ignis fallback.  The caller does not add a purchase
    gate when templates are unavailable.
    """
    root = AVATAR_DIR if avatars_dir is None else Path(avatars_dir)
    templates = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if not entry.is_dir():
            continue
        char_id = entry.name
        try:
            files = sorted(entry.iterdir(), key=lambda item: item.name)
        except OSError:
            continue
        for item in files:
            if item.is_dir() or not item.name.lower().endswith(".png"):
                continue
            try:
                template = _decode_template(char_id, item.name[:-4], item.read_bytes())
            except Exception:
                # Go LoadAvatarMatcher skips PNGs that fail to read or decode.
                continue
            templates.append(template)
    templates.sort(key=lambda item: (item.char_id, item.variant))
    if not templates:
        raise ValueError(f"no avatar PNG templates found in {root}")
    return tuple(templates)


def avatar_manifest(avatars_dir: str | Path | None = None) -> dict[str, str]:
    """SHA-256 of each on-disk avatar PNG (for provenance tests/report)."""
    root = AVATAR_DIR if avatars_dir is None else Path(avatars_dir)
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.glob("*/*.png"))
    }


def match_circle(image: np.ndarray, cx: int, cy: int, radius: int,
                 templates: tuple[_AvatarTemplate, ...]) -> AvatarMatch:
    if image is None or radius <= 0 or not templates:
        return AvatarMatch(score=-1)
    best = AvatarMatch(score=-1)
    for dy in _SHIFTS:
        for dx in _SHIFTS:
            gray, hsv = _extract_features(
                image, float(cx + dx), float(cy + dy), float(radius),
            )
            for template in templates:
                ncc = float(np.dot(gray, template.gray))
                histogram = float(np.dot(hsv, template.hsv))
                score = 0.55 * ncc + 0.45 * histogram
                if score > best.score:
                    best = AvatarMatch(
                        template.char_id, template.variant, score, ncc, histogram,
                        score >= AVATAR_THRESHOLD,
                    )
    return best


def scan_squad_wheel(image: np.ndarray, templates: tuple[_AvatarTemplate, ...]) -> tuple[AvatarMatch, ...]:
    """c3.ScanSquadWheel with c3.DefaultLayout() (1280x720 reference)."""
    if image is None or not templates:
        return tuple(AvatarMatch() for _ in range(4))
    height, width = image.shape[:2]
    ref_w, ref_h = MAA_REFERENCE_SIZE
    out = []
    for cx, cy, radius in _RADIAL_CIRCLES:
        sx = int(math.floor(cx * width / ref_w + 0.5))
        sy = int(math.floor(cy * height / ref_h + 0.5))
        sr = max(int(math.floor(radius * height / ref_h + 0.5)), 8)
        out.append(match_circle(image, sx, sy, sr, templates))
    return tuple(out)


def analyze_squad(matches, priorities: dict[str, int]) -> SquadPlan:
    """c3.AnalyzeSquad: active is slot 1; main DPS is highest carry priority."""
    matches = tuple(matches)
    active_char_id = matches[0].char_id if matches and matches[0].hit else ""
    best_prio = -1
    main_slot = 1
    main_char_id = ""
    for index, match in enumerate(matches):
        if not match.hit or not match.char_id:
            continue
        priority = priorities.get(match.char_id, 0)
        if priority > best_prio:
            best_prio = priority
            main_slot = index + 1
            main_char_id = match.char_id
    return SquadPlan(matches, active_char_id, main_slot, main_char_id)


def detect_carry_synergy(image, templates, synergies=None) -> tuple[int, CharacterSynergy]:
    """strategy.go:97-121.  Fallback is slot 1 with element ignis."""
    if image is None or templates is None:
        return 1, FALLBACK_SYNERGY
    synergies = CHARACTER_SYNERGIES if synergies is None else synergies
    matches = scan_squad_wheel(image, templates)
    priorities = {char_id: synergy.carry_priority for char_id, synergy in synergies.items()}
    plan = analyze_squad(matches, priorities)
    slot = max(plan.main_dps_slot, 1)
    active = synergies.get(plan.active_char_id) if plan.active_char_id else None
    if active is not None:
        return slot, active
    for match in matches:
        if match.hit and match.char_id in synergies:
            return slot, synergies[match.char_id]
    return slot, FALLBACK_SYNERGY


def resolve_carry(image, *, loader=load_avatar_matcher) -> tuple[int, CharacterSynergy]:
    """Detect carry from the shop-open frame; template-load failure falls back."""
    try:
        templates = loader()
    except Exception:
        templates = None
    return detect_carry_synergy(image, templates)


# Upstream PNG SHA-256 manifest (unmodified bytes, original path order).
AVATAR_MANIFEST = {
    "alf/default.png": "b003a1a1670d6e7707ea496567a185cb018a3d583e57af8f27fc76057b9723d0",
    "argos/default.png": "0bad090d7b562f748721a916a2e0ca999deb2013428cd738f9c15868e07b912d",
    "ashley/default.png": "16dcc2de4e5c518120f5ba3c035d93dad27cf05eaede5e172baf4b802d74fecc",
    "ashley/skin_magical_night.png": "2c35db552649ec71c4cc0d17d4e6c6268dd5535030065423e6ac51450f6e734b",
    "ashley/skin_new_assistant.png": "3a73bc152317c1fd58d36c6f5ec2084c36e5e9742df892e9459be68e9a2bf7ff",
    "bentham/default.png": "57c6dcc271f67ebe5988e9b88b6c0694fd2b9bb8e04190be979890d3d555e67e",
    "captain_kaboom/default.png": "63ddc0896aaed80760ae528818add3a7a75c58ad56fd152dedb09aaa7d50e4bc",
    "cordelia/default.png": "469b7d4173017fddbc30182bd5aaadce815acccb0023307d81725ff057bab922",
    "cynthia_ii/default.png": "cd31424204f6404cdeb1db1ea267d166a0250bdcfffd09ee32666b721aea641e",
    "feys/default.png": "953bd229cc4c4f223e43ae271899efeb8a8cd156c5d379f00aa459a9c30ce299",
    "firtho/default.png": "a10fa15b1906b1e839e80188baffa998a09f425b6fd3a14273ed55beaba5704f",
    "gratia/default.png": "5ff8c2dddf68a1a0843bce3177e1914d8f9e97c6edb6c49ca5479dac63ff6989",
    "grimm/default.png": "8001e1b6004a448227c4f75305f6e504dde5841a83ee272322d6b9bdb1ca4f31",
    "gucia/default.png": "dc9b83b075c6a5da6f2e1afeeacfb6c4650fa30249776fb293eae3f6a537a904",
    "lorin/default.png": "f7bf4cc80e58017d65926bde8c8350c5877723a0232a3438a11439fbc8d796db",
    "rex/default.png": "07ab16b1ee45bb5238c47d7b0302879fb1f8297e694495b64ed4481bce3b48a0",
    "skink/default.png": "cabce6a424ba198aca0cac7ebb906994c9237eb2cb804a4bab844b40c2267085",
    "susan/default.png": "895ebabe28d56a3ea06dd54942b1c42597aa22efd42c5309ed400db5ac8cb304",
    "tinsley/default.png": "1d916d818a9daf628ab581bf5454ba93071554132d87f2ea91af5130de03dd76",
}
