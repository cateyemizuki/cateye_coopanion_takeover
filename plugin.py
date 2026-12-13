"""MaiBot is the only decision-maker while the desktop is taken over.

Architecture:
- Planner decides *whether* to respond, *which channel* to use, and invokes non-reply
  desktop tools (`pet_act`, `pet_move_to`, `pet_ask`, `pet_quiet`).
- Replyer generates all spoken dialogue (for both desktop and QQ) to stay faithful to
  MaiBot's persona, embedding Coopanion `【expression, motion】` / `<expression>` markers
  when the reply targets the desktop pet.
- Desktop replies are routed through a dedicated Platform IO send gateway
  (`coopanion_desktop_egress`) to Coopanion's native `pet_say`, keeping clean spoken
  text in MaiBot history/DB and never leaking desktop bubbles to QQ.
"""

import asyncio
import base64
from collections import deque
from copy import deepcopy
import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3
from time import monotonic
from uuid import uuid4

from maibot_sdk import (
    API,
    Field,
    HookHandler,
    MaiBotPlugin,
    MessageGateway,
    PluginConfigBase,
    ReplyExtension,
    Tool,
)
from maibot_sdk.types import ErrorPolicy, HookMode, HookOrder

from .journal import Journal, encode, now
from .proactive import (
    ProactiveCompanion,
    compose_choreographed_script,
    format_ambient_activity,
    split_action_choreography,
    strip_pet_markers,
)


PLUGIN = "cateye.coopanion-takeover"
HUB = "cateye.connect-hub."
SLEEP_API = "cateye.life_belonging_to_maimai.companion_sleep_state"
SLEEP_STATES = {"awake", "asleep", "nap", "night_companion", "disabled", "unknown"}
REQUEST_EVENT = "coopanion.takeover.request"
REPLY_COMMAND = "coopanion_takeover_reply"
GATEWAY = "coopanion_desktop_ingress"
EGRESS_GATEWAY = "coopanion_desktop_egress"
DESKTOP_PLATFORM = "coopanion_desktop"
DESKTOP_SCOPE = "coopanion_desktop"
REPLY_EXT_NAME = "desktop"
REPLY_EXT_FULL = f"{PLUGIN}.{REPLY_EXT_NAME}"
NATIVE_COMMAND = "coopanion_takeover_tool"

TOOL_SCHEMAS = {
    tool["name"]: tool
    for tool in json.loads(Path(__file__).with_name("native_tools.json").read_text(encoding="utf-8"))
}
TOOLS = TOOL_SCHEMAS.keys()
GESTURE_TOOLS = {"pet_act", "reply"}
GESTURES = {"poke", "pet", "drop", "throw", "crash"}
MESSAGE_TAG = re.compile(r'^\s*<message\b[^>]*\bmsg_id="([^"]+)"')
TOOL_UNAVAILABLE = "所有 Coopanion 桌面工具当前不可用，请按本轮实际可用方式决定是否回复。"
IDENTIFIER = re.compile(r"[a-zA-Z0-9:_-]{1,160}\Z")
PROACTIVE_MARKER = "【桌面日常陪伴·主动观察】"

PROMPT = """【Coopanion 接管】
你是本会话唯一的决策者，QQ 和 Coopanion 桌面是同一个人的两个入口。
职责分工：
- 只要决定开口说话，统一交给 Replyer 按你的人设生成对话；不要自己编造气泡台词。
- 支持两种桌面发言方式：
  1. **动作+回复一体化编排（推荐）**：调用 `pet_act(actions=["happy", "reply", "hop"], chat_anlyze="...")`，把 `"reply"` 放进 `actions` 序列作为发言占位（或直接用 `reply` 的 `plugin_options` 传 `actions`）；前置动作会先播放，`"reply"` 位置自动交给 Replyer 生成符合人设的可见回复并回填（保留句中微表情），说完后再播后置动作。
  2. **纯发言或跨渠道发言**：直接调用 `reply`（桌面来信、桌宠交互和桌面主动陪伴默认发往桌宠气泡，QQ 来信默认发往 QQ；仅需跨渠道时才在 `plugin_options` 显式填 `channel`）。
- 仅做无声动作/移动/提问/安静：使用 `pet_act`（不含 `"reply"`）、`pet_move_to`、`pet_ask`、`pet_quiet`。
- 桌面回复不支持 QQ 表情包，发往桌面时不要附带 `attach_emoji`。流水同步仅用于展示，重连不会重复执行。"""

DESKTOP_REPLY_GUIDANCE = """【Coopanion 桌面气泡回复要求】
这条回复会直接由你桌面上的桌宠气泡说出来，不会发往 QQ。
- 完全保持你平时的人设与自然口语，短小轻快，一两句话为一个气泡，避免大段长文。
- 可在气泡开头使用 `【动作或表情】`（例如 `【微笑, 招手】`）先做动作再起新气泡，或在句中使用 `<表情>`（例如 `<歪头>`）边说边切表情。
- 不必每句话都硬加标记，贴合当下情绪自然穿插即可；所有标记词必须严格来自下方当前形象词表（词表外自造词会被略过）。"""

REPLY_EXT_PARAMETERS = {
    "type": "object",
    "properties": {
        "channel": {
            "type": "string",
            "enum": ["desktop", "qq"],
            "description": "可选。显式指定本次回复出口：desktop 走桌宠气泡，qq 走 QQ 私聊；省略时自动跟随当前触发来源。",
        },
        "actions": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 8,
            "description": "可选。桌面动作编排序列，可用 \"reply\" 作为发言占位，例如 [\"happy\", \"reply\", \"hop\"]。",
        },
    },
    "additionalProperties": False,
}


class PluginSettings(PluginConfigBase):
    config_version: str = Field(default="0.3.0", json_schema_extra={"hidden": True, "disabled": True})
    enabled: bool = Field(default=True, description="允许桌面查询接管状态。")


class SyncSession(PluginConfigBase):
    session_id: str = Field(default="", description="额外会话 ID")
    enabled: bool = Field(default=False, description="同步文字")
    media: bool = Field(default=False, description="同时同步附件")


class BridgeSettings(PluginConfigBase):
    takeover_enabled: bool = Field(default=False, description="启用 MaiBot 接管。关闭后桌面收到明确停用状态。")
    shared_key: str = Field(
        default="",
        description="接管插件与本机 Cateye 客户端共同使用的随机密钥。",
        json_schema_extra={"x-widget": "password"},
    )
    target_qq: str = Field(default="", description="陪伴者 QQ 号。")
    target_session: str = Field(default="", description="该 QQ 唯一对应的宿主私聊会话 ID。")
    target_media: bool = Field(default=True, description="同步目标私聊附件")
    extra_sessions: list[SyncSession] = Field(default_factory=list, description="额外同步的会话，仅供查看")
    media_days: int = Field(default=7, ge=1, le=365, description="新附件缓存天数，不影响升级前的附件")


class ProactiveSettings(PluginConfigBase):
    enabled: bool = Field(default=True, description="开启桌面拟人化主动陪伴与活动吐槽（走 Planner 决策 + Replyer 发言）。")
    activity_awareness: bool = Field(default=True, description="允许感知桌面当前运行的游戏与应用（仅内存态，不入库）。")
    game_comment_enabled: bool = Field(default=True, description="打游戏、长时间游玩或刚打完切出时偶尔自然吐槽或互动。")
    daily_max_count: int = Field(default=8, ge=0, le=30, description="每日桌面主动搭话上限（0 表示关闭主动触发）。")
    min_interval_minutes: int = Field(default=35, ge=5, le=240, description="两次桌面主动搭话之间的最小冷却间隔（分钟）。")
    min_chat_gap_minutes: int = Field(default=10, ge=1, le=120, description="最近一次互动后至少间隔多少分钟才允许主动搭话。")
    long_session_minutes: int = Field(default=50, ge=15, le=240, description="连续游玩或专注多少分钟后进入长时陪伴观察期。")
    quiet_hours: str = Field(
        default="01:00-07:30",
        description="生活插件睡眠状态不可用时的深夜免打扰兜底时段（HH:MM-HH:MM，留空表示不限制）。",
    )


class Settings(PluginConfigBase):
    plugin: PluginSettings = Field(default_factory=PluginSettings)
    bridge: BridgeSettings = Field(default_factory=BridgeSettings)
    proactive: ProactiveSettings = Field(default_factory=ProactiveSettings)


def error(code):
    return {"ok": False, "error": code}


def display_id(message_id):
    """Match Maisaka's message_id_alias.to_display_message_id for coo: IDs."""
    return "m" + base64.b32encode(hashlib.sha1(message_id.encode()).digest()).decode().lower()[:6]


def trigger_id(items):
    # Skip context injected by other plugins, never use a display name or a body substring.
    for item in reversed(items):
        if item.get("item_type") == "UserMessageItem":
            for part in reversed(item.get("parts", [])):
                if match := MESSAGE_TAG.match(part.get("text") or ""):
                    return match[1]
    return None


def items_contain_marker(items, marker):
    for item in reversed(items or ()):
        for part in item.get("parts", ()):
            if part.get("type") == "text" and marker in (part.get("text") or ""):
                return True
    return False


def sync_scope(bridge):
    target = bridge.target_session.strip()
    sessions = {target} if target else set()
    media = sessions.copy() if bridge.target_media else set()
    for row in bridge.extra_sessions:
        sid = row.session_id.strip()
        if row.enabled and sid and sid != target:
            sessions.add(sid)
            if row.media:
                media.add(sid)
    return sessions, media


def desktop_tool(name):
    schema = TOOL_SCHEMAS[name]
    return Tool(
        name,
        description=schema["description"],
        parameters=schema["parameters"],
        platforms="qq",
        chat_scope="private",
        core_tool=True,
        visibility="visible",
        timeout_ms=40000,
    )


def append_prompt(items, block):
    """Append to the last system item's text using MaiBot's hook item schema."""
    revised = list(items)
    for i in range(len(revised) - 1, -1, -1):
        item = revised[i]
        if item.get("item_type") == "SystemMessageItem":
            prefix = [
                part
                for part in item["parts"]
                if not (part.get("type") == "text" and part.get("text", "").lstrip().startswith("【Coopanion 接管】"))
            ]
            revised[i] = {**item, "parts": [*prefix, {"type": "text", "text": "\n\n" + block}]}
            return revised
    revised.insert(
        0,
        {
            "item_type": "SystemMessageItem",
            "meta": {"item_id": uuid4().hex, "logical_turn_id": None, "timestamp": now()},
            "parts": [{"type": "text", "text": block}],
        },
    )
    return revised


def bounded_integer(value):
    return type(value) is int and 0 <= value < 2**53


def sanitize_pet_env(raw):
    """Validate figure environment metadata (body / vocab / moves) pushed by desktop-world."""
    if not isinstance(raw, dict):
        return None
    env_hash = raw.get("hash")
    if not isinstance(env_hash, str) or not (1 <= len(env_hash) <= 64):
        return None
    figure = raw.get("figure") if isinstance(raw.get("figure"), str) else ""
    body = raw.get("body") if isinstance(raw.get("body"), str) else ""
    vocab = raw.get("vocab") if isinstance(raw.get("vocab"), str) else ""
    moves = raw.get("moves") if isinstance(raw.get("moves"), str) else ""
    if len(figure) > 120 or len(body) > 1000 or len(vocab) > 12000 or len(moves) > 4000:
        return None
    if not (vocab.strip() or body.strip() or moves.strip()):
        return None
    return {
        "hash": env_hash.strip(),
        "figure": figure.strip(),
        "body": body.strip(),
        "vocab": vocab.strip(),
        "moves": moves.strip(),
    }


def extract_explicit_channel(reply_tool_args):
    if not isinstance(reply_tool_args, dict):
        return None
    opts = reply_tool_args.get("plugin_options")
    if not isinstance(opts, dict):
        return None
    ext = opts.get(REPLY_EXT_FULL)
    if isinstance(ext, dict) and ext.get("channel") in {"desktop", "qq"}:
        return ext["channel"]
    return None


def extract_choreography_actions(reply_tool_args):
    if not isinstance(reply_tool_args, dict):
        return None
    opts = reply_tool_args.get("plugin_options")
    if not isinstance(opts, dict):
        return None
    ext = opts.get(REPLY_EXT_FULL)
    if not isinstance(ext, dict):
        return None
    raw = ext.get("actions")
    if isinstance(raw, list) and raw:
        cleaned = [str(w).strip() for w in raw if isinstance(w, str) and w.strip()]
        return cleaned[:8] if cleaned else None
    return None


def extract_planner_thought(items):
    parts = []
    for item in items or ():
        if item.get("item_type") == "FunctionCallItem":
            continue
        if isinstance(item.get("text"), str) and item["text"].strip():
            parts.append(item["text"].strip())
        for part in item.get("parts") or ():
            if part.get("type") == "text" and isinstance(part.get("text"), str) and part["text"].strip():
                parts.append(part["text"].strip())
    joined = " ".join(parts).strip()
    return joined[:260] if joined else ""


class CoopanionTakeover(MaiBotPlugin):
    config_model = Settings

    def get_components(self):
        components = super().get_components()
        try:
            config = self.config
        except RuntimeError:
            config = None
        session = config.bridge.target_session.strip() if config and config.bridge.takeover_enabled else ""
        result = []
        for item in components:
            scoped = item["name"] in TOOLS or (
                item["name"] == REPLY_EXT_NAME and str(item.get("type", "")).upper() == "REPLY_EXTENSION"
            )
            if not scoped:
                result.append(item)
            elif session:
                result.append({**item, "allowed_session": [session]})
        return result

    async def on_load(self):
        self._route = None
        self._lease = 0.0
        self._hub_ok_until = 0.0
        self._pet_env = None
        self._pet_env_hash = ""
        self._inputs = {}
        self._inputs_by_id = {}
        self._planning = None
        self._last_planner_origin = None
        self._last_planner_origin_until = 0.0
        self._active_proactive = None
        self._pending_choreography = None
        self._pending_desktop_deliveries = deque()
        self._desktop_batch_until = 0.0
        self._thinking_until = 0.0
        self._sleep = "unknown"
        self._cleanup_at = 0.0
        data = self.ctx.paths.data_dir
        data.mkdir(parents=True, exist_ok=True)
        self._journal = Journal(data / "coopanion.sqlite3")
        self._proactive = ProactiveCompanion(data / "proactive_state.json")
        self._maintenance = asyncio.create_task(self._maintain())

    async def on_unload(self):
        self._lease = 0.0
        if task := getattr(self, "_maintenance", None):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._subscription("unsubscribe")

    async def _subscription(self, operation: str):
        # The API proxy's first argument is itself named api_name.
        return await self.ctx.call_capability(
            "api.call",
            api_name=HUB + operation,
            args={"event": REQUEST_EVENT, "api_name": PLUGIN + ".desktop_request"},
        )

    async def on_config_update(self, scope: str, config_data: dict, version: str) -> None:
        del config_data, version
        if scope == "self":
            self._lease = 0.0
            self._hub_ok_until = 0.0
            self._inputs.clear()
            self._inputs_by_id.clear()
            self._planning = None
            self._last_planner_origin = None
            self._last_planner_origin_until = 0.0
            self._active_proactive = None
            self._pending_choreography = None
            self._pending_desktop_deliveries.clear()
            self._desktop_batch_until = 0.0
            self._thinking_until = 0.0
            self._sleep = "unknown"

    async def _maintain(self):
        while True:
            try:
                await asyncio.wait_for(self._subscription("subscribe"), 4)
                await self._refresh_route()
                await self._refresh_sleep()
                await self._maybe_trigger_proactive()
                if monotonic() >= self._cleanup_at:
                    try:
                        self._journal.expire_media()
                        self._cleanup_at = monotonic() + 3600
                    except sqlite3.OperationalError as exc:
                        self._cleanup_at = monotonic() + 60
                        self.ctx.logger.warning("附件缓存清理推迟: %s", type(exc).__name__)
            except (TimeoutError, OSError, RuntimeError) as exc:
                self._route = None
                self.ctx.logger.warning("Coopanion 接管链路状态暂时不可读: %s", type(exc).__name__)
            await asyncio.sleep(6)

    async def _refresh_sleep(self):
        route = self._active_route()
        state = "unknown"
        if route:
            try:
                status = await asyncio.wait_for(
                    self.ctx.api.call(SLEEP_API, version="1", session_id=route["stream_id"]),
                    1.2,
                )
                if (
                    isinstance(status, dict)
                    and status.get("state") in SLEEP_STATES
                    and route is self._active_route()
                ):
                    state = status["state"]
            except (TimeoutError, RuntimeError, OSError) as exc:
                if self._sleep != "unknown":
                    self.ctx.logger.warning("生活插件睡眠状态暂不可用: %s", type(exc).__name__)
        self._sleep = state

    async def _maybe_trigger_proactive(self):
        route = self._active_route()
        if not route:
            return
        if self._active_proactive and self._active_proactive["until"] > monotonic():
            return
        online = monotonic() < self._lease and await self._available()
        thinking = monotonic() < self._thinking_until
        trigger = self._proactive.evaluate(
            self.config.proactive,
            sleep_state=self._sleep,
            online=online,
            thinking=thinking,
        )
        if not trigger:
            return
        turn_id = "coo-proactive-" + uuid4().hex[:12]
        self._proactive.record_attempt()
        self._active_proactive = {
            "kind": "desktop_proactive",
            "turn_id": turn_id,
            "moment": trigger["moment"],
            "until": monotonic() + 90.0,
            "handled": False,
        }
        result = await self._dispatch_proactive_turn(
            stream_id=route["stream_id"],
            intent=trigger["intent"],
            reason=trigger["reason"],
            metadata={"cateye_coo_proactive": turn_id, "cateye_coo_moment": trigger["moment"]},
        )
        if not result.get("success"):
            self._active_proactive = None
            self.ctx.logger.debug("桌面主动陪伴未入队: %s", result.get("error") or "unknown")
        else:
            self.ctx.logger.info("已发起桌面主动陪伴观察: moment=%s", trigger["moment"])

    async def _dispatch_proactive_turn(self, *, stream_id: str, intent: str, reason: str, metadata: dict) -> dict:
        payload = {"stream_id": stream_id, "intent": intent, "reason": reason, "metadata": metadata}
        try:
            host = getattr(self.ctx, "maisaka", None)
            trigger = getattr(getattr(host, "proactive", None), "trigger", None)
            if callable(trigger):
                resp = await asyncio.wait_for(trigger(**payload), 4.0)
            else:
                resp = await asyncio.wait_for(
                    self.ctx.call_capability("maisaka.proactive.trigger", **payload),
                    4.0,
                )
        except (TimeoutError, OSError, RuntimeError) as exc:
            return {"success": False, "error": type(exc).__name__}
        if isinstance(resp, dict):
            ok = resp.get("success") is not False and resp.get("queued") is not False
            return {"success": ok, **resp}
        return {"success": bool(resp)}

    async def _refresh_route(self):
        previous = self._route
        route = await asyncio.wait_for(self._resolve_route(), 4) if self.config.bridge.takeover_enabled else None
        if route != previous:
            self._lease = 0.0
        self._route = route
        if route is None and previous:
            await self.ctx.gateway.update_state(GATEWAY, ready=False)
            await self.ctx.gateway.update_state(EGRESS_GATEWAY, ready=False)

    @MessageGateway("receive", name=GATEWAY, platform="qq", protocol="cateye-coopanion")
    async def desktop_ingress(self, **kwargs):
        """Declare the same host route as the verified companion session."""

    @MessageGateway("send", name=EGRESS_GATEWAY, platform=DESKTOP_PLATFORM, protocol="cateye-coopanion")
    async def desktop_egress(self, message=None, **kwargs):
        """Deliver Replyer-generated desktop replies to Coopanion via native pet_say."""
        del kwargs
        if not isinstance(message, dict):
            return {"success": False, "error": "invalid_outbound_message"}
        info = message.get("message_info") or {}
        metadata = info.get("additional_config") or {}
        if "cateye_coo_script" in metadata:
            script = str(metadata.get("cateye_coo_script") or "")
        else:
            script = str(message.get("processed_plain_text") or "")
        if not script.strip():
            # Absorb trailing non-text segments (e.g. emoji) on a desktop reply without leaking to QQ.
            return {"success": True, "external_message_id": "coo-skip:" + uuid4().hex}
        if not await self._available():
            return {"success": False, "error": TOOL_UNAVAILABLE}
        request_id = "native-" + uuid4().hex
        try:
            resp = await self.ctx.api.call(
                HUB + "call",
                command=NATIVE_COMMAND,
                timeout=36,
                args={
                    "key": self.config.bridge.shared_key,
                    "id": request_id,
                    "name": "pet_say",
                    "args": {"script": script},
                },
            )
        except (TimeoutError, OSError, RuntimeError):
            return {"success": False, "error": "桌宠发言回执暂不可用，请勿自动重发。"}
        if not isinstance(resp, dict) or resp.get("error"):
            return {"success": False, "error": (resp.get("error") if isinstance(resp, dict) else "") or TOOL_UNAVAILABLE}
        result = resp.get("data")
        if not isinstance(result, dict) or not result.get("ok"):
            return {"success": False, "error": (result.get("error") if isinstance(result, dict) else "") or TOOL_UNAVAILABLE}
        self._thinking_until = 0.0
        self._proactive.note_interaction()
        if self._active_proactive and self._active_proactive["until"] > monotonic() and not self._active_proactive["handled"]:
            self._active_proactive["handled"] = True
            self._proactive.record_spoken()
        return {"success": True, "external_message_id": "coo-say:" + request_id}

    @ReplyExtension(
        REPLY_EXT_NAME,
        description="控制本次回复发往 Coopanion 桌面桌宠还是 QQ 私聊；仅在需要主动跨渠道时填写，默认跟随当前触发来源。",
        parameters=REPLY_EXT_PARAMETERS,
        platforms="qq",
        chat_scope="private",
        timeout_ms=5000,
    )
    async def desktop_reply_extension(self, **kwargs):
        del kwargs
        return {}

    async def _resolve_route(self):
        cfg = self.config.bridge
        if not (cfg.shared_key and cfg.target_qq and cfg.target_session):
            return None
        result = await self.ctx.chat.get_private_streams(platform="qq")
        rows = result.get("streams") if isinstance(result, dict) else result
        for stream in rows or ():
            if str(stream.get("stream_id")) != cfg.target_session or str(stream.get("user_id")) != cfg.target_qq:
                continue
            if stream.get("platform") != "qq" or stream.get("group_id") or not stream.get("account_id"):
                return None
            account_id = str(stream["account_id"])
            ingress_ok = await self.ctx.gateway.update_state(
                GATEWAY,
                ready=True,
                platform="qq",
                account_id=account_id,
                scope=str(stream.get("scope") or ""),
            )
            egress_ok = await self.ctx.gateway.update_state(
                EGRESS_GATEWAY,
                ready=True,
                platform=DESKTOP_PLATFORM,
                account_id=account_id,
                scope=DESKTOP_SCOPE,
            )
            if ingress_ok and egress_ok:
                return stream
        return None

    def _active_route(self):
        route = self._route
        cfg = self.config
        if (
            cfg.bridge.takeover_enabled
            and cfg.bridge.shared_key
            and route
            and route["stream_id"] == cfg.bridge.target_session
            and str(route["user_id"]) == cfg.bridge.target_qq
        ):
            return route
        return None

    def _record(self, kind, message):
        if not self.config.bridge.takeover_enabled or not self.config.bridge.shared_key or not isinstance(message, dict):
            return
        session = str(message.get("session_id") or "")
        ident = str(message.get("message_id") or "")
        sessions, media = sync_scope(self.config.bridge)
        if session not in sessions or not ident:
            return
        info = message.get("message_info") or {}
        user, group, metadata = (info.get(k) or {} for k in ("user_info", "group_info", "additional_config"))
        via_desktop_in = kind == "incoming" and ident.startswith("coo:") and metadata.get("cateye_coo") == "desktop"
        via_desktop_out = kind == "outgoing" and (
            message.get("platform") == DESKTOP_PLATFORM or metadata.get("cateye_coo_route") == "desktop"
        )
        plain_text = message.get("processed_plain_text") or ""
        if via_desktop_out and not plain_text.strip():
            return
        if session == self.config.bridge.target_session:
            if not (via_desktop_in and metadata.get("cateye_coo_kind") == "touch"):
                self._proactive.note_interaction()
        origin = "desktop" if (via_desktop_in or via_desktop_out) else message.get("platform", "")
        action = metadata.get("cateye_coo_kind") if via_desktop_in else ("pet_say" if via_desktop_out else None)
        self._journal.capture(
            f"{kind}:{session}:{ident}",
            session,
            {
                "id": ident,
                "direction": kind,
                "origin": origin,
                "action": action,
                "touch": metadata.get("cateye_coo_touch") if via_desktop_in else None,
                "label": group.get("group_name") or user.get("user_nickname") or user.get("user_cardname") or "",
                "timestamp": message.get("timestamp") or now(),
                "text": plain_text,
                "segments": message.get("raw_message") or [],
                "reply_to": message.get("reply_to"),
            },
            media_days=self.config.bridge.media_days if session in media else 0,
        )

    @HookHandler(
        "chat.receive.after_process",
        name="coopanion_takeover_observe_input",
        mode=HookMode.OBSERVE,
        order=HookOrder.LATE,
        timeout_ms=2500,
        error_policy=ErrorPolicy.SKIP,
    )
    async def observe_input(self, message=None, **kwargs):
        del kwargs
        self._record("incoming", message)

    @HookHandler(
        "send_service.after_send",
        name="coopanion_takeover_observe_output",
        mode=HookMode.OBSERVE,
        order=HookOrder.LATE,
        timeout_ms=2500,
        error_policy=ErrorPolicy.SKIP,
    )
    async def observe_output(self, message=None, sent=False, **kwargs):
        del kwargs
        if sent is True:
            self._record("outgoing", message)

    @API("desktop_request", version="1", public=True, description="接收 Cateye 统一连接的桌面请求。")
    async def desktop_request(self, event="", data=None, **kwargs):
        del kwargs
        if event != REQUEST_EVENT or not isinstance(data, dict):
            return
        key = self.config.bridge.shared_key
        received = data.get("key")
        rid = data.get("id")
        if (
            not key
            or not isinstance(received, str)
            or not hmac.compare_digest(key.encode(), received.encode())
            or not isinstance(rid, str)
            or not IDENTIFIER.fullmatch(rid)
        ):
            return
        try:
            result = await self._dispatch(data.get("op"), data.get("args") or {})
        except (ValueError, OSError, TimeoutError, RuntimeError) as exc:
            self.ctx.logger.warning("Coopanion 请求处理失败: %s", type(exc).__name__)
            result = error("operation_failed")
        poll = data.get("op") == "poll"
        args = data.get("args")
        ready = (
            poll
            and isinstance(args, dict)
            and args.get("ready") is True
            and result.get("mode") == "active"
            and result.get("paired") is True
        )
        if poll and not ready:
            self._lease = 0.0
        receipt = await self.ctx.api.call(
            HUB + "call",
            command=REPLY_COMMAND,
            timeout=4,
            args={"id": rid, "key": key, "result": result},
        )
        if ready and isinstance(receipt, dict) and receipt.get("result") == "accepted" and not receipt.get("error"):
            self._lease = monotonic() + 14.0

    async def _dispatch(self, op, args):
        if not isinstance(args, dict):
            return error("invalid_args")
        if not self.config.bridge.takeover_enabled:
            return {"ok": True, "mode": "disabled"} if op == "poll" else error("disabled")
        route = self._active_route()
        sessions, media_sessions = sync_scope(self.config.bridge)
        scope = encode([self.config.bridge.target_session, sorted(sessions), sorted(media_sessions)])
        epoch = self._journal.epoch + "-" + hashlib.sha256(scope.encode()).hexdigest()[:16]
        if op == "poll":
            after = args.get("after", 0) if args.get("epoch") == epoch else 0
            if not bounded_integer(after):
                return error("invalid_cursor")
            incoming_env = sanitize_pet_env(args.get("env"))
            if incoming_env is not None:
                self._pet_env = incoming_env
                self._pet_env_hash = incoming_env["hash"]
            if self.config.proactive.activity_awareness and "activity" in args:
                self._proactive.update_activity(args.get("activity"))
            client_hash = args.get("env_hash") if isinstance(args.get("env_hash"), str) else ""
            need_env = bool(client_hash and client_hash != self._pet_env_hash)
            rows, more = self._journal.page(after, sessions, media_sessions)
            payload = {
                "ok": True,
                "mode": "active",
                "paired": bool(route),
                "epoch": epoch,
                "target": self.config.bridge.target_session,
                "sleep": self._sleep if route else "unknown",
                "thinking": bool(route and monotonic() < self._thinking_until),
                "rows": rows,
                "more": more,
            }
            if need_env:
                payload["need_env"] = True
            return payload
        if op == "media":
            seq, part, offset = (args.get(k) for k in ("seq", "part", "offset"))
            if args.get("epoch") != epoch or not all(map(bounded_integer, (seq, part, offset))):
                return error("invalid_media_cursor")
            media = self._journal.media(seq, part, offset, media_sessions)
            return {"ok": True, **media} if media else error("media_missing")
        if op == "input":
            return await self._submit(route, args)
        return error("unknown_operation")

    async def _submit(self, route, args):
        if not route:
            return error("companion_route_unavailable")
        ident, text, parts = args.get("input_id"), args.get("text", ""), args.get("media", [])
        if not isinstance(ident, str) or not IDENTIFIER.fullmatch(ident):
            return error("invalid_input_id")
        if not isinstance(text, str) or len(text) > 8000 or not isinstance(parts, list) or len(parts) > 4:
            return error("invalid_content")
        touch = args.get("touch")
        is_touch = ident.startswith("touch:")
        if is_touch and (parts or args.get("action") or not text.strip()):
            return error("invalid_content")
        if touch is not None:
            counts = touch.get("counts") if isinstance(touch, dict) else None
            if (
                not is_touch
                or not isinstance(counts, dict)
                or not counts
                or not bounded_integer(touch.get("at"))
                or any(k not in GESTURES or not bounded_integer(n) or n == 0 for k, n in counts.items())
            ):
                return error("invalid_content")
            touch = {"counts": counts, "at": touch["at"]}
        segments = [{"type": "text", "data": text}] if text.strip() else []
        for item in parts:
            if (
                not isinstance(item, dict)
                or item.get("type") not in {"image", "voice"}
                or not isinstance(item.get("base64"), str)
                or not item["base64"]
                or len(item["base64"]) > 2 * 1024 * 1024
            ):
                return error("unsupported_media")
            segments.append({"type": item["type"], "data": "", "binary_data_base64": item["base64"]})
        action_id = args.get("action")
        if action_id:
            if not isinstance(action_id, str) or not action_id.startswith("action:") or parts:
                return error("invalid_answer")
            saved = self._journal.get(action_id)
            if not saved or saved[0] != route["stream_id"] or saved[1].get("action") != "pet_ask":
                return error("invalid_answer")
            question = saved[1]
            if not text.strip() or (text not in question.get("options", ()) and not question.get("own")):
                return error("invalid_answer")
            ident = "answer:" + action_id
            segments = [{"type": "text", "data": f"{text}\n（回答桌面提问：{question['text']}）"}]
        if not segments:
            return error("empty_input")
        message_id = "coo:" + hashlib.sha256(ident.encode()).hexdigest()
        digest = hashlib.sha256(encode(segments).encode()).hexdigest()
        state = self._journal.claim(message_id, digest)
        if state == "accepted":
            return {"ok": True, "id": message_id}
        if state != "new":
            return error({"conflict": "input_id_conflict", "rejected": "host_rejected"}.get(state, "delivery_uncertain"))
        alias = display_id(message_id)
        kind = "touch" if is_touch else "answer" if action_id else "message"
        now_m = monotonic()
        self._inputs = {k: v for k, v in self._inputs.items() if v["until"] > now_m}
        self._inputs_by_id = {k: v for k, v in self._inputs_by_id.items() if v["until"] > now_m}
        entry = {
            "kind": kind,
            "message_id": message_id,
            "until": now_m + 180.0,
            "handled": False,
            "acted": False,
            "replied": False,
        }
        self._inputs[alias] = entry
        self._inputs_by_id[message_id] = entry
        nickname = re.sub(r"(?:（桌面）)+$", "", str(route.get("user_nickname") or ""))
        accepted = await self.ctx.gateway.route_message(
            GATEWAY,
            {
                "platform": "qq",
                "account_id": str(route["account_id"]),
                "scope": str(route.get("scope") or ""),
                "timestamp": now(),
                "message_id": message_id,
                "message_info": {
                    "user_info": {
                        "user_id": str(route["user_id"]),
                        "user_nickname": nickname or "陪伴目标",
                        "user_cardname": str(route.get("user_cardname") or ""),
                    },
                    "group_info": None,
                },
                "raw_message": segments,
            },
            route_metadata={
                "cateye_coo": "desktop",
                "cateye_coo_action": action_id,
                "cateye_coo_kind": kind,
                "cateye_coo_touch": touch,
            },
            external_message_id=message_id,
            dedupe_key=message_id,
        )
        self._journal.finish(message_id, "accepted" if accepted else "rejected")
        if not accepted:
            self._inputs.pop(alias, None)
            self._inputs_by_id.pop(message_id, None)
        return {"ok": True, "id": message_id} if accepted else error("host_rejected")

    def _origin_from_items(self, items):
        now_m = monotonic()
        tid = trigger_id(items or ())
        if tid:
            origin = self._inputs.get(tid)
            if origin and origin["until"] > now_m:
                return origin
        if self._active_proactive and self._active_proactive["until"] > now_m:
            if items_contain_marker(items, PROACTIVE_MARKER):
                return self._active_proactive
        return None

    def _origin_for_reply(self, reply_message_id="", items=None):
        now_m = monotonic()
        mid = str(reply_message_id or "").strip()
        if mid:
            origin = self._inputs_by_id.get(mid) or self._inputs.get(mid)
            if origin and origin["until"] > now_m:
                return origin
            if mid.startswith("coo:"):
                return {"kind": "message", "message_id": mid, "until": now_m + 60.0, "handled": False}
            return None
        if items is not None:
            found = self._origin_from_items(items)
            if found is not None:
                return found
        if self._last_planner_origin and self._last_planner_origin_until > now_m:
            return self._last_planner_origin
        if self._active_proactive and self._active_proactive["until"] > now_m:
            return self._active_proactive
        return None

    def _decide_reply_channel(self, reply_tool_args, origin, available):
        explicit = extract_explicit_channel(reply_tool_args)
        desktop_only = bool(origin and origin.get("kind") in {"touch", "desktop_proactive"})
        if desktop_only:
            return "desktop" if available else "abort_offline"
        if explicit == "qq":
            return "qq"
        if explicit == "desktop":
            return "desktop" if available else "abort_offline"
        if origin is not None:
            return "desktop" if available else "qq"
        return "qq"

    async def _available(self):
        now_m = monotonic()
        if not self._active_route() or now_m >= self._lease:
            self._hub_ok_until = 0.0
            return False
        if now_m < self._hub_ok_until:
            return True
        try:
            status = await asyncio.wait_for(self.ctx.api.call(HUB + "status"), 0.7)
        except (TimeoutError, OSError, RuntimeError):
            self._hub_ok_until = 0.0
            return False
        ok = bool(
            isinstance(status, dict)
            and status.get("connected")
            and {REPLY_COMMAND, NATIVE_COMMAND} <= set(status.get("known_commands") or ())
        )
        self._hub_ok_until = now_m + 2.5 if ok else 0.0
        return ok

    @HookHandler(
        "maisaka.planner.before_request",
        name="coopanion_takeover_planner",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
        timeout_ms=1700,
        error_policy=ErrorPolicy.SKIP,
    )
    async def planner(self, **kwargs):
        def tool_name(definition):
            if isinstance(definition, dict):
                return definition.get("name") or (definition.get("function") or {}).get("name")
            return None

        tool_defs = list(kwargs.get("tool_definitions") or ())
        target = self.config.bridge.target_session
        in_takeover = bool(self.config.bridge.takeover_enabled and target and kwargs.get("session_id") == target)
        available = in_takeover and any(tool_name(d) in TOOLS for d in tool_defs) and await self._available()
        if not available:
            tool_defs = [d for d in tool_defs if tool_name(d) not in TOOLS]
        if not in_takeover:
            if len(tool_defs) == len(kwargs.get("tool_definitions") or ()):
                return {"action": "continue"}
            return {"action": "continue", "modified_kwargs": {**kwargs, "tool_definitions": tool_defs}}
        origin = self._origin_from_items(kwargs.get("items") or ())
        self._planning = origin
        self._last_planner_origin = origin
        self._last_planner_origin_until = monotonic() + 90.0 if origin else 0.0
        if origin and origin["kind"] == "touch" and self._sleep in {"asleep", "nap"}:
            origin["handled"] = True
            origin["acted"] = True
            origin["replied"] = True
        self._thinking_until = monotonic() + 45.0 if origin and not origin["handled"] and available else 0.0
        if origin and origin["kind"] == "touch":
            allowed = set()
            if not origin.get("handled"):
                if not origin.get("acted"):
                    allowed.add("pet_act")
                if not origin.get("replied"):
                    allowed.add("reply")
            origin["allowed"] = {tool_name(d) for d in tool_defs} & allowed
            tool_defs = [d for d in tool_defs if tool_name(d) in allowed or tool_name(d) == "wait"]
            for i, definition in enumerate(tool_defs):
                if tool_name(definition) == "wait":
                    wait = {
                        **definition.get("function", definition),
                        "description": "结束这组手势，等待新消息。",
                        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
                    }
                    tool_defs[i] = {**definition, "function": wait} if "function" in definition else wait
        block = self._planner_prompt_block(available, origin)
        items = append_prompt(kwargs.get("items") or (), block)
        self.ctx.logger.debug(
            "Coopanion Planner 系统提示词已追加，原生桌宠工具可用=%s，词表已就绪=%s，origin=%s",
            available,
            bool(available and self._pet_env),
            origin["kind"] if origin else "qq",
        )
        return {"action": "continue", "modified_kwargs": {**kwargs, "items": items, "tool_definitions": tool_defs}}

    def _rewrite_pet_act_reply(self, call, items, origin):
        """Rewrite pet_act(actions=[..., 'reply', ...]) into a native reply call carrying desktop choreography."""
        if call.get("item_type") != "FunctionCallItem":
            return None
        tc = call.get("tool_call") or {}
        if tc.get("func_name") != "pet_act":
            return None
        raw_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        before, has_reply, after = split_action_choreography(raw_args.get("actions"))
        if not has_reply:
            return None
        normalized = [*before, "reply", *after][:8]
        self._pending_choreography = {"actions": normalized, "until": monotonic() + 45.0}
        anlyze = str(raw_args.get("chat_anlyze") or "").strip()
        if not anlyze:
            anlyze = extract_planner_thought(items)
        if not anlyze:
            seq = " -> ".join(normalized)
            if origin and origin.get("kind") == "touch":
                anlyze = f"对方刚与桌宠进行了互动，准备按动作序列（{seq}）自然回应一句。"
            elif origin and origin.get("kind") == "desktop_proactive":
                anlyze = f"桌宠准备在桌面上主动搭话，按动作序列（{seq}）自然说一句。"
            else:
                anlyze = f"准备通过桌宠按动作序列（{seq}）自然回复当前对话。"
        reply_args = {
            "chat_anlyze": anlyze,
            "after_reply": "wait",
            "plugin_options": {
                REPLY_EXT_FULL: {
                    "channel": "desktop",
                    "actions": normalized,
                }
            },
        }
        style = raw_args.get("reply_style")
        if style in {"简短表达", "正常回复", "长回复"}:
            reply_args["reply_style"] = style
        elif origin and origin.get("kind") == "touch":
            reply_args["reply_style"] = "简短表达"
        return {
            **call,
            "tool_call": {
                **tc,
                "func_name": "reply",
                "args": reply_args,
            },
        }

    def _active_choreography(self, reply_tool_args, *, consume=False):
        actions = extract_choreography_actions(reply_tool_args)
        if actions:
            if consume:
                self._pending_choreography = None
            return actions
        pending = self._pending_choreography
        if pending and pending["until"] > monotonic():
            if consume:
                self._pending_choreography = None
            return list(pending["actions"])
        self._pending_choreography = None
        return None

    @HookHandler(
        "maisaka.planner.after_response",
        name="coopanion_takeover_planned",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
        timeout_ms=1000,
        error_policy=ErrorPolicy.SKIP,
    )
    async def planned(self, **kwargs):
        if kwargs.get("session_id") != self.config.bridge.target_session:
            return {"action": "continue"}
        origin = self._planning
        self._planning = None
        items = list(kwargs.get("output_items") or ())
        calls = [i for i in items if i.get("item_type") == "FunctionCallItem"]
        if not origin or origin["kind"] != "touch":
            rewritten_any = False
            new_items = []
            for item in items:
                rewritten = self._rewrite_pet_act_reply(item, items, origin)
                if rewritten is not None:
                    new_items.append(rewritten)
                    rewritten_any = True
                else:
                    new_items.append(item)
            items = new_items
            calls = [i for i in items if i.get("item_type") == "FunctionCallItem"]
            names = {i["tool_call"]["func_name"] for i in calls}
            if origin:
                if not names or names & (set(TOOLS) | {"reply", "wait", "stop"}):
                    self._thinking_until = 0.0
                    if names & (set(TOOLS) | {"wait", "stop"}):
                        origin["handled"] = True
                if names & {"wait", "stop"}:
                    origin["until"] = 0.0
                    if origin.get("kind") == "desktop_proactive":
                        self._active_proactive = None
            # When Planner invokes reply + desktop action in the same batch, execute pet_act/pet_move_to
            # before reply so reply's default after_reply="wait" does not cancel the motion.
            if "reply" in names and (names & {"pet_act", "pet_move_to"}):
                non_calls = [i for i in items if i.get("item_type") != "FunctionCallItem"]
                pre_actions = [i for i in calls if i["tool_call"]["func_name"] in {"pet_act", "pet_move_to"}]
                other_calls = [i for i in calls if i["tool_call"]["func_name"] not in {"pet_act", "pet_move_to"}]
                return {
                    "action": "continue",
                    "modified_kwargs": {**kwargs, "output_items": [*non_calls, *pre_actions, *other_calls]},
                }
            if rewritten_any:
                return {"action": "continue", "modified_kwargs": {**kwargs, "output_items": items}}
            return {"action": "continue"}

        # A gesture allows pet_act(actions=[..., "reply", ...]) OR up to one pet_act and/or one desktop reply,
        # never a QQ fallback or a timed follow-up.
        self._thinking_until = 0.0
        allowed = origin.get("allowed", set())
        selected = []
        if not origin.get("handled") and monotonic() < self._lease:
            act_call = next(
                (i for i in calls if i["tool_call"]["func_name"] == "pet_act" and "pet_act" in allowed),
                None,
            )
            reply_call = next(
                (i for i in calls if i["tool_call"]["func_name"] == "reply" and "reply" in allowed),
                None,
            )
            rewritten_act = self._rewrite_pet_act_reply(act_call, items, origin) if act_call is not None else None
            if rewritten_act is not None and "reply" in allowed:
                origin["acted"] = True
                origin["replied"] = True
                origin["handled"] = True
                selected.append(rewritten_act)
            else:
                if act_call is not None and rewritten_act is None:
                    origin["acted"] = True
                    selected.append(act_call)
                if reply_call is not None:
                    origin["replied"] = True
                    origin["handled"] = True
                    args = dict(reply_call["tool_call"].get("args") or {})
                    args["after_reply"] = "wait"
                    args.pop("wait_seconds", None)
                    args.pop("attach_emoji", None)
                    selected.append({**reply_call, "tool_call": {**reply_call["tool_call"], "args": args}})
        if not selected:
            origin["handled"] = True
            origin["until"] = 0.0
            meta = calls[0]["meta"] if calls else {"item_id": uuid4().hex, "logical_turn_id": None, "timestamp": now()}
            selected = [{
                "item_type": "FunctionCallItem",
                "meta": meta,
                "tool_call": {
                    "call_id": calls[0]["tool_call"]["call_id"] if calls else "call_" + uuid4().hex,
                    "func_name": "wait",
                    "args": {},
                    "extra_content": {},
                },
            }]
        return {"action": "continue", "modified_kwargs": {**kwargs, "output_items": selected}}

    def _planner_prompt_block(self, available, origin):
        source = ""
        if origin:
            if origin["kind"] == "touch":
                source = (
                    "\n本轮消息来自 Coo（Coopanion）桌宠动作通知，不当作用户说的话。"
                    "轻触可以无声结束（wait）、只用 `pet_act` 做动作，或者在 `pet_act` 的 `actions` 里放进 `\"reply\"` 占位（例如 `[\"happy\", \"reply\", \"hop\"]`）实现先做动作→由 Replyer 生成台词→再做收尾动作。"
                    "放下或抛出表示已松手。禁止发 QQ、追问或定时续聊。"
                )
            elif origin["kind"] == "desktop_proactive":
                source = (
                    "\n本轮为 Coo 桌面主动陪伴观察。想开口吐槽或搭话就调用 `reply`（默认走桌宠气泡），"
                    "想无声互动就用 `pet_act` 或 `pet_move_to`，觉得不适合打扰就直接 `wait`。不要发 QQ。"
                )
            else:
                source = "\n本轮消息来自 Coo（Coopanion）桌面，调用 `reply` 默认直接回复到桌宠气泡。"
        base = PROMPT + source + ("\n本轮原生桌宠工具可用。" if available else "\n" + TOOL_UNAVAILABLE)
        if self.config.proactive.activity_awareness:
            ambient = format_ambient_activity(self._proactive.activity)
            if ambient:
                base += "\n\n" + ambient
        if not (available and self._pet_env):
            return base
        sections = []
        if self._pet_env.get("body"):
            sections.append(f"当前桌宠形象：{self._pet_env['body']}")
        if self._pet_env.get("vocab"):
            sections.append(
                "调用 `pet_act` 的 `actions` 时，除特殊发言占位 `\"reply\"` 外，其余动作词必须严格使用下方当前形象词表里的名称或英文 id：\n"
                + self._pet_env["vocab"]
            )
        if self._pet_env.get("moves"):
            sections.append(self._pet_env["moves"])
        if not sections:
            return base
        return base + "\n\n【当前桌宠形象与动作词表】\n" + "\n\n".join(sections)

    def _desktop_replyer_prompt(self, origin, actions=None):
        parts = [DESKTOP_REPLY_GUIDANCE]
        if actions:
            before, _, after = split_action_choreography(actions)
            steps = []
            if before:
                steps.append(f"前置动作 [{', '.join(before)}]")
            steps.append("你的发言")
            if after:
                steps.append(f"后置动作 [{', '.join(after)}]")
            parts.append(
                "【本轮动作编排】已安排序列："
                + " → ".join(steps)
                + "。请顺着这套动作情绪自然说出对应台词，无需重复把前置/后置动作写进正文；若句中需要微表情变化，仍可穿插 `<表情>`。"
            )
        if origin and origin.get("kind") == "touch":
            parts.append("本轮是对桌宠被轻戳/抚摸/放下等动作的即时反应，按当下心情简短自然说一句即可。")
        elif origin and origin.get("kind") == "desktop_proactive":
            parts.append("本轮是你待在对方桌面上随口主动搭话或吐槽，不用回复旧消息，轻松自然、简短贴人设，别像系统提醒。")
        if self._pet_env:
            if self._pet_env.get("body"):
                parts.append(f"当前桌宠形象：{self._pet_env['body']}")
            if self._pet_env.get("vocab"):
                parts.append("【当前桌宠表情与动作词表】\n" + self._pet_env["vocab"])
        return "\n\n".join(parts)

    @HookHandler(
        "maisaka.replyer.before_request",
        name="coopanion_takeover_replyer_prepare",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
        timeout_ms=1700,
        error_policy=ErrorPolicy.SKIP,
    )
    async def replyer_before_request(self, **kwargs):
        target = self.config.bridge.target_session
        if not (self.config.bridge.takeover_enabled and target and kwargs.get("session_id") == target):
            return {"action": "continue"}
        available = await self._available()
        origin = self._origin_for_reply(kwargs.get("reply_message_id"))
        channel = self._decide_reply_channel(kwargs.get("reply_tool_args"), origin, available)
        if channel == "abort_offline":
            self._pending_choreography = None
            return {
                "action": "abort",
                "custom_result": {"reason": "Coopanion 桌宠当前离线，本次桌面回复已取消（未改发 QQ）。"},
            }
        if channel != "desktop":
            return {"action": "continue"}
        actions = self._active_choreography(kwargs.get("reply_tool_args"), consume=False)
        addon = self._desktop_replyer_prompt(origin, actions=actions)
        existing = str(kwargs.get("extra_prompt") or "").strip()
        combined = f"{existing}\n\n{addon}" if existing else addon
        self.ctx.logger.debug(
            "Coopanion Replyer 已切换至桌面气泡模式，词表已注入=%s，编排=%s",
            bool(self._pet_env),
            actions,
        )
        return {"action": "continue", "modified_kwargs": {**kwargs, "extra_prompt": combined}}

    @HookHandler(
        "maisaka.reply.before_post_process",
        name="coopanion_takeover_reply_route",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
        timeout_ms=1700,
        error_policy=ErrorPolicy.SKIP,
    )
    async def before_post_process(self, **kwargs):
        target = self.config.bridge.target_session
        if not (self.config.bridge.takeover_enabled and target and kwargs.get("session_id") == target):
            return {"action": "continue"}
        available = await self._available()
        origin = self._origin_for_reply(kwargs.get("reply_message_id"))
        channel = self._decide_reply_channel(kwargs.get("reply_tool_args"), origin, available)
        if channel == "abort_offline":
            self._pending_choreography = None
            return {
                "action": "abort",
                "custom_result": {"reason": "Coopanion 桌宠当前离线，本次桌面回复已取消（未改发 QQ）。"},
            }
        if channel != "desktop":
            return {"action": "continue"}
        raw_script = str(kwargs.get("response") or "").strip()
        if not raw_script:
            return {"action": "continue"}
        actions = self._active_choreography(kwargs.get("reply_tool_args"), consume=True)
        final_script = compose_choreographed_script(actions, raw_script) if actions else raw_script
        clean_text = strip_pet_markers(final_script) or raw_script
        now_m = monotonic()
        while self._pending_desktop_deliveries and self._pending_desktop_deliveries[0]["until"] <= now_m:
            self._pending_desktop_deliveries.popleft()
        self._pending_desktop_deliveries.append(
            {"clean": clean_text, "script": final_script, "until": now_m + 30.0}
        )
        self._desktop_batch_until = now_m + 15.0
        return {
            "action": "continue",
            "modified_kwargs": {
                **kwargs,
                "response": clean_text,
                "enable_splitter": False,
                "enable_chinese_typo": False,
            },
        }

    def _pop_desktop_delivery(self, plain_text):
        now_m = monotonic()
        while self._pending_desktop_deliveries and self._pending_desktop_deliveries[0]["until"] <= now_m:
            self._pending_desktop_deliveries.popleft()
        text = str(plain_text or "").strip()
        for idx, item in enumerate(self._pending_desktop_deliveries):
            if item["clean"] == text:
                del self._pending_desktop_deliveries[idx]
                return item["script"]
        if self._pending_desktop_deliveries and text:
            return self._pending_desktop_deliveries.popleft()["script"]
        if not text and now_m < self._desktop_batch_until:
            return ""
        return None

    @HookHandler(
        "send_service.before_send",
        name="coopanion_takeover_route_send",
        mode=HookMode.BLOCKING,
        order=HookOrder.EARLY,
        timeout_ms=1700,
        error_policy=ErrorPolicy.SKIP,
    )
    async def before_send(self, message=None, **kwargs):
        target = self.config.bridge.target_session
        if not (self.config.bridge.takeover_enabled and target and isinstance(message, dict)):
            return {"action": "continue"}
        if str(message.get("session_id") or "") != target:
            return {"action": "continue"}
        route = self._active_route()
        if not route:
            return {"action": "continue"}
        script = self._pop_desktop_delivery(message.get("processed_plain_text"))
        if script is None:
            return {"action": "continue"}
        mutated = deepcopy(message)
        mutated["platform"] = DESKTOP_PLATFORM
        mutated["scope"] = DESKTOP_SCOPE
        mutated["account_id"] = str(route["account_id"])
        info = mutated.setdefault("message_info", {})
        add_cfg = info.setdefault("additional_config", {})
        if not isinstance(add_cfg, dict):
            add_cfg = {}
            info["additional_config"] = add_cfg
        add_cfg["cateye_coo_route"] = "desktop"
        add_cfg["cateye_coo_script"] = script
        return {
            "action": "continue",
            "modified_kwargs": {
                **kwargs,
                "message": mutated,
                "typing": False,
                "set_reply": False,
            },
        }

    async def _native_tool(self, name, context):
        target = self.config.bridge.target_session
        stream = context.get("stream_id") or context.get("chat_id") or context.get("session_id")
        if not target or stream != target or not await self._available():
            return {"success": False, "error": TOOL_UNAVAILABLE}
        schema = TOOL_SCHEMAS[name]["parameters"]
        args = {arg: context[arg] for arg in schema["properties"] if arg in context}
        if name == "pet_act":
            # Native Coopanion pet_act only accepts motion/expression words; strip reply placeholder & hints.
            before, _, after = split_action_choreography(args.get("actions"))
            pure_actions = [*before, *after][:6]
            if not pure_actions:
                return {"success": False, "error": "缺少有效的桌宠动作词。"}
            args = {"actions": pure_actions}
        if not set(schema.get("required", ())) <= args.keys():
            return {"success": False, "error": "缺少原生工具的必填参数。"}
        request_id = "native-" + uuid4().hex
        try:
            resp = await self.ctx.api.call(
                HUB + "call",
                command=NATIVE_COMMAND,
                timeout=36,
                args={"key": self.config.bridge.shared_key, "id": request_id, "name": name, "args": args},
            )
        except (TimeoutError, OSError, RuntimeError):
            return {"success": False, "error": "桌宠执行回执暂不可用，勿自动重发。"}
        if not isinstance(resp, dict) or resp.get("error"):
            return {"success": False, "error": (resp.get("error") if isinstance(resp, dict) else "") or TOOL_UNAVAILABLE}
        result = resp.get("data")
        if not isinstance(result, dict) or not result.get("ok"):
            return {"success": False, "error": (result.get("error") if isinstance(result, dict) else "") or TOOL_UNAVAILABLE}
        if name == "pet_quiet":
            self._proactive.set_quiet(float(args.get("minutes") or 0))
        if self._active_proactive and self._active_proactive["until"] > monotonic() and not self._active_proactive["handled"]:
            self._active_proactive["handled"] = True
            if name == "pet_ask":
                self._proactive.record_spoken()
        receipt = result.get("text") or "原生桌宠已执行。"
        question = result.get("ask") if name == "pet_ask" else None
        self._journal.capture(
            "action:" + request_id,
            target,
            {
                "id": request_id,
                "direction": "action",
                "origin": "desktop",
                "timestamp": now(),
                "action": name,
                "text": args.get("question") or receipt,
                **({"options": question["options"], "own": question["own"], "text": question["question"]} if question else {}),
            },
        )
        return {"success": True, "content": receipt}

    @desktop_tool("pet_ask")
    async def pet_ask(self, **kwargs):
        return await self._native_tool("pet_ask", kwargs)

    @desktop_tool("pet_move_to")
    async def pet_move_to(self, **kwargs):
        return await self._native_tool("pet_move_to", kwargs)

    @desktop_tool("pet_act")
    async def pet_act(self, **kwargs):
        return await self._native_tool("pet_act", kwargs)

    @desktop_tool("pet_quiet")
    async def pet_quiet(self, **kwargs):
        return await self._native_tool("pet_quiet", kwargs)


def create_plugin():
    return CoopanionTakeover()
