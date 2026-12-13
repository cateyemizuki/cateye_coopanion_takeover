"""Desktop activity awareness, marker hygiene, and lifelike proactive companion gating."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import random
import re
from time import monotonic, time
from typing import Any, Callable, Optional


ACTIVITY_CATEGORIES = {"game", "media", "dev", "browser", "chat", "other"}
EVENT_KINDS = {"started", "ended"}

# Match Coopanion pet_say markers: 【expr, motion】 and <expr> (short non-nested tokens).
_BLOCK_MARKER = re.compile(r"【[^【】\n]{1,48}】")
_INLINE_MARKER = re.compile(r"<[^<>\n]{1,32}>")
_QUIET_RANGE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")
_CATEGORY_LABELS = {
    "game": "游戏",
    "media": "影音/视频",
    "dev": "开发/工作",
    "browser": "浏览网页",
    "chat": "聊天",
    "other": "桌面应用",
}


def strip_pet_markers(script: str) -> str:
    """Remove Coopanion 【...】 / <...> motion and expression markers for clean chat history."""
    if not isinstance(script, str) or not script:
        return ""
    cleaned = _BLOCK_MARKER.sub(" ", script)
    cleaned = _INLINE_MARKER.sub("", cleaned)
    lines = [re.sub(r"[ \t]{2,}", " ", line).strip() for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def split_action_choreography(actions: Any) -> tuple[list[str], bool, list[str]]:
    """Split a pet_act/reply actions sequence around the special 'reply' placeholder.

    Returns (before_actions, has_reply_slot, after_actions).
    Duplicate 'reply' tokens and empty strings are ignored.
    """
    if not isinstance(actions, (list, tuple)):
        return [], False, []
    before: list[str] = []
    after: list[str] = []
    seen_reply = False
    for raw in actions:
        if not isinstance(raw, str):
            continue
        token = raw.strip()
        if not token:
            continue
        if token.lower() == "reply":
            seen_reply = True
            continue
        if seen_reply:
            after.append(token)
        else:
            before.append(token)
    return before, seen_reply, after


def compose_choreographed_script(actions: Any, reply_script: str) -> str:
    """Fill the 'reply' slot in an action sequence with Replyer's output as a Coopanion script.

    Example: actions=["happy", "reply", "hop"], reply_script="早安<shy>"
    -> "【happy】早安<shy>【hop】"
    If reply_script already opens with 【...】, before_actions are merged cleanly into it.
    """
    body = str(reply_script or "").strip()
    if not body:
        return ""
    before, _, after = split_action_choreography(actions)
    if before:
        lead_match = re.match(r"^【([^【】\n]{1,48})】\s*", body)
        if lead_match:
            existing = [w.strip() for w in re.split(r"[,，、\s]+", lead_match.group(1)) if w.strip()]
            merged: list[str] = []
            seen: set[str] = set()
            for word in [*before, *existing]:
                key = word.lower()
                if key not in seen:
                    seen.add(key)
                    merged.append(word)
            body = f"【{', '.join(merged)}】" + body[lead_match.end():]
        else:
            body = f"【{', '.join(before)}】" + body
    if after:
        body = body + f"【{', '.join(after)}】"
    return body


def _bounded_int(value: Any, *, lo: int = 0, hi: int = 86400 * 7) -> int:
    if type(value) is not int:
        return lo
    return max(lo, min(hi, value))


def _clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit].strip()


def sanitize_activity(raw: Any) -> Optional[dict[str, Any]]:
    """Validate transient desktop foreground activity snapshot sent by desktop-world."""
    if not isinstance(raw, dict):
        return None
    idle_sec = _bounded_int(raw.get("idle_sec", 0), lo=0, hi=86400 * 7)
    if raw.get("private") is True:
        return {
            "private": True,
            "idle_sec": idle_sec,
            "observed_at": monotonic(),
        }
    process = _clean_text(raw.get("process"), 80).lower()
    label = _clean_text(raw.get("label"), 80)
    title = _clean_text(raw.get("title"), 100)
    if not (process or label):
        return None
    category = raw.get("category") if raw.get("category") in ACTIVITY_CATEGORIES else "other"
    duration_sec = _bounded_int(raw.get("duration_sec", 0), lo=0, hi=86400 * 7)
    fullscreen = bool(raw.get("fullscreen", False))
    session_key = _clean_text(raw.get("session_key"), 120) or f"{process}:{label}"
    event = None
    raw_event = raw.get("recent_event")
    if isinstance(raw_event, dict) and raw_event.get("kind") in EVENT_KINDS:
        ev_label = _clean_text(raw_event.get("label"), 80)
        ev_cat = raw_event.get("category") if raw_event.get("category") in ACTIVITY_CATEGORIES else "other"
        ev_dur = _bounded_int(raw_event.get("duration_sec", 0), lo=0, hi=86400 * 7)
        ev_key = _clean_text(raw_event.get("key"), 120)
        if ev_label and ev_key:
            event = {
                "kind": raw_event["kind"],
                "key": ev_key,
                "label": ev_label,
                "category": ev_cat,
                "duration_sec": ev_dur,
            }
    return {
        "private": False,
        "process": process,
        "label": label or process,
        "title": title,
        "category": category,
        "fullscreen": fullscreen,
        "idle_sec": idle_sec,
        "duration_sec": duration_sec,
        "session_key": session_key,
        "recent_event": event,
        "observed_at": monotonic(),
    }


def in_quiet_hours(spec: str, current: Optional[datetime] = None) -> bool:
    """Return True if local time falls within an HH:MM-HH:MM quiet window."""
    if not isinstance(spec, str) or not spec.strip():
        return False
    match = _QUIET_RANGE.match(spec)
    if not match:
        return False
    sh, sm, eh, em = (int(g) for g in match.groups())
    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
        return False
    start = sh * 60 + sm
    end = eh * 60 + em
    if start == end:
        return False
    now_dt = current or datetime.now()
    minute = now_dt.hour * 60 + now_dt.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def format_duration_zh(seconds: int) -> str:
    minutes = max(1, int(seconds) // 60)
    if minutes < 60:
        return f"约 {minutes} 分钟"
    hours, rem = divmod(minutes, 60)
    return f"约 {hours} 小时" if rem < 10 else f"约 {hours} 小时 {rem} 分钟"


def format_ambient_activity(activity: Optional[dict[str, Any]], *, max_age_sec: float = 45.0) -> str:
    """Build a single non-intrusive factual background line for Planner context."""
    if not activity or activity.get("private"):
        return ""
    if monotonic() - activity.get("observed_at", 0.0) > max_age_sec:
        return ""
    if activity.get("idle_sec", 0) >= 600:
        return "【当前桌面状态】对方已离开键鼠超过 10 分钟。"
    label = activity.get("label") or activity.get("process") or ""
    if not label:
        return ""
    cat_zh = _CATEGORY_LABELS.get(activity.get("category", "other"), "应用")
    dur = activity.get("duration_sec", 0)
    extra = f"，已持续{format_duration_zh(dur)}" if dur >= 180 else ""
    fs = "（全屏）" if activity.get("fullscreen") and activity.get("category") == "game" else ""
    return (
        f"【当前桌面活动】对方正在使用：{label}（{cat_zh}{fs}{extra}）。"
        "这只是你待在桌面上自然看到的背景，对话相关或想自然带一句时再提，不要刻意报幕。"
    )


class ProactiveCompanion:
    """Lifelike desktop proactive trigger gate inspired by MaiBot's life plugin.

    Principles:
    - Never writes dialogue itself; only surfaces factual moments to MaiBot Planner.
    - Respects sleep state, quiet mode, AFK/idle, recent chat gap, cooldown, and persisted daily budget.
    - Uses probabilistic pacing rather than mechanical fixed-interval reminders.
    """

    def __init__(
        self,
        state_path: Path,
        *,
        rng: Optional[Callable[[], float]] = None,
        clock: Optional[Callable[[], float]] = None,
        now_dt: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._path = Path(state_path)
        self._rng = rng or random.random
        self._clock = clock or time
        self._now_dt = now_dt or datetime.now
        self._activity: Optional[dict[str, Any]] = None
        self._last_interaction: float = 0.0
        self._last_eval: float = 0.0
        self._quiet_until: float = 0.0
        self._state: dict[str, Any] = self._load_state()
        # Transient dedupe keys so the same game start / end / milestone is not re-triggered.
        self._handled_sessions: set[str] = set()
        self._long_milestone: dict[str, int] = {}

    def _today(self) -> str:
        return self._now_dt().strftime("%Y-%m-%d")

    def _load_state(self) -> dict[str, Any]:
        today = self._today()
        default = {"date": today, "used": 0, "last_trigger_ts": 0.0, "last_attempt_ts": 0.0}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default
        if not isinstance(raw, dict) or raw.get("date") != today:
            return default
        used = raw.get("used")
        if type(used) is not int or used < 0:
            used = 0
        return {
            "date": today,
            "used": used,
            "last_trigger_ts": float(raw.get("last_trigger_ts") or 0.0),
            "last_attempt_ts": float(raw.get("last_attempt_ts") or 0.0),
        }

    def _save_state(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp.write_text(json.dumps(self._state, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._path)
        except OSError:
            pass

    def _roll_day(self) -> None:
        today = self._today()
        if self._state.get("date") != today:
            self._state = {"date": today, "used": 0, "last_trigger_ts": 0.0, "last_attempt_ts": 0.0}
            self._handled_sessions.clear()
            self._long_milestone.clear()
            self._save_state()

    @property
    def activity(self) -> Optional[dict[str, Any]]:
        return self._activity

    @property
    def used_today(self) -> int:
        self._roll_day()
        return int(self._state["used"])

    def update_activity(self, raw: Any) -> Optional[dict[str, Any]]:
        snap = sanitize_activity(raw)
        if snap is not None:
            self._activity = snap
        return snap

    def note_interaction(self) -> None:
        self._last_interaction = self._clock()

    def set_quiet(self, minutes: float) -> None:
        if minutes <= 0:
            self._quiet_until = 0.0
        else:
            self._quiet_until = self._clock() + float(minutes) * 60.0

    def is_quiet(self) -> bool:
        return self._clock() < self._quiet_until

    def record_attempt(self) -> None:
        """Record that Planner was invited to consider a proactive moment."""
        self._roll_day()
        self._state["last_attempt_ts"] = self._clock()
        self._save_state()

    def record_spoken(self) -> None:
        """Consume daily proactive budget only when the pet actually spoke or acted."""
        self._roll_day()
        self._state["used"] = int(self._state["used"]) + 1
        self._state["last_trigger_ts"] = self._clock()
        self._save_state()

    def evaluate(
        self,
        cfg: Any,
        *,
        sleep_state: str,
        online: bool,
        thinking: bool,
    ) -> Optional[dict[str, Any]]:
        """Decide whether to invite MaiBot Planner for a natural desktop companion turn."""
        if not (getattr(cfg, "enabled", False) and online) or thinking:
            return None
        self._roll_day()
        now_ts = self._clock()
        # Evaluate at most once every 30s to keep probability math well-calibrated.
        if now_ts - self._last_eval < 30.0:
            return None
        self._last_eval = now_ts

        if self.is_quiet():
            return None
        if sleep_state in {"asleep", "nap"}:
            return None
        if sleep_state == "unknown" and in_quiet_hours(getattr(cfg, "quiet_hours", ""), self._now_dt()):
            return None

        daily_max = max(0, int(getattr(cfg, "daily_max_count", 8)))
        if daily_max <= 0 or self._state["used"] >= daily_max:
            return None

        min_chat_gap = max(60.0, float(getattr(cfg, "min_chat_gap_minutes", 10)) * 60.0)
        if self._last_interaction and (now_ts - self._last_interaction) < min_chat_gap:
            return None

        min_interval = max(300.0, float(getattr(cfg, "min_interval_minutes", 35)) * 60.0)
        if self._state["last_trigger_ts"] and (now_ts - self._state["last_trigger_ts"]) < min_interval:
            return None

        # Even if Planner chose silence last time, wait at least 12 min before nudging Planner again.
        if self._state["last_attempt_ts"] and (now_ts - self._state["last_attempt_ts"]) < 720.0:
            return None

        activity = self._activity if getattr(cfg, "activity_awareness", True) else None
        if activity is not None and (monotonic() - activity.get("observed_at", 0.0) > 60.0):
            activity = None
        if activity is not None and activity.get("idle_sec", 0) >= 300:
            return None

        candidate = self._pick_moment(cfg, activity, now_ts)
        if candidate is None:
            return None

        if self._rng() >= candidate["prob"]:
            return None

        if candidate.get("dedupe_key"):
            self._handled_sessions.add(candidate["dedupe_key"])
            if len(self._handled_sessions) > 128:
                self._handled_sessions.clear()
        if candidate.get("milestone_key") is not None:
            self._long_milestone[candidate["milestone_key"]] = candidate["milestone_val"]
            if len(self._long_milestone) > 64:
                self._long_milestone.clear()

        return self._build_trigger(candidate, activity)

    def _pick_moment(self, cfg: Any, activity: Optional[dict[str, Any]], now_ts: float) -> Optional[dict[str, Any]]:
        game_enabled = bool(getattr(cfg, "game_comment_enabled", True))
        long_sec = max(900, int(getattr(cfg, "long_session_minutes", 50)) * 60)

        if activity and not activity.get("private"):
            cat = activity.get("category", "other")
            label = activity.get("label") or activity.get("process") or ""
            dur = int(activity.get("duration_sec", 0))
            skey = str(activity.get("session_key") or label)
            ev = activity.get("recent_event")

            # 1. Just finished a game session (>= 15 min) — highest naturalness, doesn't disturb gameplay.
            if game_enabled and ev and ev.get("kind") == "ended" and ev.get("category") == "game" and ev.get("duration_sec", 0) >= 900:
                dkey = f"ended:{ev['key']}"
                if dkey not in self._handled_sessions:
                    return {
                        "moment": "game_ended",
                        "prob": 0.55,
                        "dedupe_key": dkey,
                        "fact": f"对方刚退出了玩了{format_duration_zh(ev['duration_sec'])}的游戏《{ev['label']}》，切回到了 {label}。",
                        "vibe": "刚打完一局切回桌面，是最自然、不打扰操作的搭话时机。可以随口吐槽或问一句刚那局怎么样，也可以只轻轻互动一下。",
                    }

            # 2. Settled into a game (2~10 minutes in) — occasional playful reaction.
            if game_enabled and cat == "game" and 120 <= dur <= 600:
                dkey = f"started:{skey}"
                if dkey not in self._handled_sessions:
                    return {
                        "moment": "game_started",
                        "prob": 0.22,
                        "dedupe_key": dkey,
                        "fact": f"对方打开了游戏《{label}》，已经玩了{format_duration_zh(dur)}。",
                        "vibe": "你正蹲在桌面上看对方开打。如果觉得有趣可以顺手吐槽一句或打个气，觉得会打扰操作就只做一个安静小动作或继续看着。",
                    }

            # 3. Long continuous gaming session (every long_sec + 45min step).
            if game_enabled and cat == "game" and dur >= long_sec:
                step = 1 + (dur - long_sec) // 2700
                if self._long_milestone.get(skey, 0) < step:
                    return {
                        "moment": "game_long_session",
                        "prob": 0.25,
                        "milestone_key": skey,
                        "milestone_val": step,
                        "fact": f"对方已经连续玩《{label}》{format_duration_zh(dur)}了，还在专注操作。",
                        "vibe": "可以按你的人设随口吐槽、围观或者顺带关心一下，别像生硬的健康弹窗或系统提醒；如果不合适说话就安静陪着。",
                    }

            # 4. Long continuous dev/work/media session.
            if cat in {"dev", "media"} and dur >= long_sec + 900:
                step = 1 + (dur - (long_sec + 900)) // 3600
                if self._long_milestone.get(skey, 0) < step:
                    kind_desc = "写代码/折腾项目" if cat == "dev" else "看视频/刷内容"
                    return {
                        "moment": "work_long_session",
                        "prob": 0.16,
                        "milestone_key": skey,
                        "milestone_val": step,
                        "fact": f"对方已经在 {label} 里连续{kind_desc}{format_duration_zh(dur)}了。",
                        "vibe": "想凑过去随口搭句话或伸个懒腰引起注意都可以，保持自然轻快，别说教。",
                    }

        # 5. Gentle spontaneous companion check-in when user is active and chat has been quiet >= 45 min.
        chat_quiet = (now_ts - self._last_interaction) if self._last_interaction else 3600.0
        if chat_quiet >= 2700.0:
            if activity and not activity.get("private"):
                label = activity.get("label") or activity.get("process") or "电脑"
                fact = f"你正陪在对方桌面上，对方目前在用 {label}，已经有一阵没聊天了。"
            else:
                fact = "你正待在对方桌面上，已经有一阵没聊天了。"
            return {
                "moment": "spontaneous_company",
                "prob": 0.045,
                "fact": fact,
                "vibe": "随性陪在桌边，想随口聊两句、吐槽眼前看到的东西，或者只做个可爱的小动作都可以，没话聊就直接 wait。",
            }
        return None

    def _build_trigger(self, candidate: dict[str, Any], activity: Optional[dict[str, Any]]) -> dict[str, Any]:
        moment = candidate["moment"]
        intent = (
            f"【桌面日常陪伴·主动观察】\n"
            f"{candidate['fact']}\n"
            f"{candidate['vibe']}\n"
            "决定权完全在你：想开口就调用 reply（会由 Replyer 按你的人设通过桌宠气泡说出，并可自然穿插表情动作）；"
            "如果当前有查看屏幕的工具且你想先瞄一眼画面再吐槽，可以先看一眼再决定；"
            "只想无声互动可以调用 pet_act 或 pet_move_to；觉得现在安静陪着更好就直接 wait。"
            "本次仅限桌面陪伴，不要发 QQ。"
        )
        return {
            "moment": moment,
            "intent": intent,
            "reason": f"coopanion_desktop_{moment}",
            "activity_label": (activity or {}).get("label", ""),
        }
