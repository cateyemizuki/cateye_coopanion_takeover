"""Unit tests for Coopanion takeover Replyer routing and lifelike proactive gating."""

from __future__ import annotations

import asyncio
from datetime import datetime
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest


ROOT = Path(__file__).resolve().parents[1]


def _install_fake_sdk():
    """Minimal maibot_sdk shim for offline unit testing without host runtime."""
    if "maibot_sdk" in sys.modules:
        return
    sdk = types.ModuleType("maibot_sdk")
    sdk_types = types.ModuleType("maibot_sdk.types")

    class _Enum:
        BLOCKING = "blocking"
        OBSERVE = "observe"
        EARLY = "early"
        LATE = "late"
        SKIP = "skip"

    sdk_types.ErrorPolicy = _Enum
    sdk_types.HookMode = _Enum
    sdk_types.HookOrder = _Enum

    class FieldInfo:
        def __init__(self, default=None, default_factory=None, **kwargs):
            self.default = default
            self.default_factory = default_factory

    def Field(default=None, *, default_factory=None, **kwargs):
        return FieldInfo(default=default, default_factory=default_factory, **kwargs)

    class PluginConfigBase:
        def __init__(self, **kwargs):
            for name, val in type(self).__dict__.items():
                if isinstance(val, FieldInfo):
                    if name in kwargs:
                        setattr(self, name, kwargs[name])
                    elif val.default_factory is not None:
                        setattr(self, name, val.default_factory())
                    else:
                        setattr(self, name, val.default)
            for k, v in kwargs.items():
                if not hasattr(self, k):
                    setattr(self, k, v)

    def _decorator(*args, **kwargs):
        def wrap(fn):
            fn._component_meta = (args, kwargs)
            return fn
        return wrap

    class MaiBotPlugin:
        def get_components(self):
            return []

    sdk.API = _decorator
    sdk.Field = Field
    sdk.HookHandler = _decorator
    sdk.MaiBotPlugin = MaiBotPlugin
    sdk.MessageGateway = _decorator
    sdk.PluginConfigBase = PluginConfigBase
    sdk.ReplyExtension = _decorator
    sdk.Tool = _decorator

    sys.modules["maibot_sdk"] = sdk
    sys.modules["maibot_sdk.types"] = sdk_types


_install_fake_sdk()
pkg = types.ModuleType("cateye_coopanion_takeover")
pkg.__path__ = [str(ROOT)]
sys.modules["cateye_coopanion_takeover"] = pkg

from cateye_coopanion_takeover import plugin as plugin_mod  # noqa: E402
from cateye_coopanion_takeover.proactive import (  # noqa: E402
    ProactiveCompanion,
    compose_choreographed_script,
    format_ambient_activity,
    in_quiet_hours,
    sanitize_activity,
    split_action_choreography,
    strip_pet_markers,
)


class _FakeAPI:
    def __init__(self):
        self.calls = []
        self.connected = True

    async def call(self, name, **kwargs):
        self.calls.append((name, kwargs))
        if name.endswith("status"):
            return {
                "connected": self.connected,
                "known_commands": [plugin_mod.REPLY_COMMAND, plugin_mod.NATIVE_COMMAND],
            }
        if name.endswith("call"):
            return {"data": {"ok": True, "text": "已执行"}}
        return {"ok": True}


class _FakeGateway:
    async def update_state(self, *args, **kwargs):
        return True

    async def route_message(self, *args, **kwargs):
        return True


class _FakeLogger:
    def debug(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass


class TestMarkersAndProactive(unittest.TestCase):
    def test_strip_pet_markers(self):
        raw = "【微笑, 招手】博士，打完这把<歪头>记得喝水\n【鼓掌】赢了真不错"
        self.assertEqual(strip_pet_markers(raw), "博士，打完这把记得喝水\n赢了真不错")
        self.assertEqual(strip_pet_markers("【微笑】"), "")

    def test_choreography_split_and_compose(self):
        self.assertEqual(split_action_choreography(["happy", "reply", "hop"]), (["happy"], True, ["hop"]))
        self.assertEqual(split_action_choreography(["happy", "wave"]), (["happy", "wave"], False, []))
        self.assertEqual(
            compose_choreographed_script(["happy", "reply", "hop"], "博士怎么又拎我<shy>"),
            "【happy】博士怎么又拎我<shy>【hop】",
        )
        # Merges cleanly when Replyer already starts with 【...】
        self.assertEqual(
            compose_choreographed_script(["happy", "reply", "hop"], "【happy, smile】早安"),
            "【happy, smile】早安【hop】",
        )
        self.assertEqual(
            compose_choreographed_script(["reply", "hop"], "收到"),
            "收到【hop】",
        )

    def test_quiet_hours_overnight_and_daytime(self):
        self.assertTrue(in_quiet_hours("01:00-07:30", datetime(2026, 12, 13, 2, 15)))
        self.assertFalse(in_quiet_hours("01:00-07:30", datetime(2026, 12, 13, 14, 0)))
        self.assertTrue(in_quiet_hours("23:30-07:00", datetime(2026, 12, 13, 23, 45)))
        self.assertTrue(in_quiet_hours("23:30-07:00", datetime(2026, 12, 13, 6, 30)))
        self.assertFalse(in_quiet_hours("23:30-07:00", datetime(2026, 12, 13, 8, 0)))

    def test_sanitize_activity_privacy(self):
        priv = sanitize_activity({"private": True, "process": "1password.exe", "title": "secret", "idle_sec": 12})
        self.assertEqual(priv["private"], True)
        self.assertNotIn("process", priv)
        self.assertEqual(format_ambient_activity(priv), "")

    def test_proactive_gates_and_game_transitions(self):
        with tempfile.TemporaryDirectory() as td:
            now_ts = [1_700_000_000.0]
            cfg = plugin_mod.ProactiveSettings()
            comp = ProactiveCompanion(
                Path(td) / "proactive.json",
                rng=lambda: 0.0,
                clock=lambda: now_ts[0],
                now_dt=lambda: datetime(2026, 12, 13, 15, 0),
            )
            comp.update_activity({
                "private": False,
                "process": "eldenring.exe",
                "label": "艾尔登法环",
                "category": "game",
                "fullscreen": True,
                "idle_sec": 5,
                "duration_sec": 240,
                "session_key": "elden:1",
            })
            # Asleep blocks trigger.
            self.assertIsNone(comp.evaluate(cfg, sleep_state="asleep", online=True, thinking=False))
            now_ts[0] += 40
            # Quiet mode blocks trigger.
            comp.set_quiet(10)
            self.assertIsNone(comp.evaluate(cfg, sleep_state="awake", online=True, thinking=False))
            comp.set_quiet(0)
            now_ts[0] += 40
            # Awake + game started passes.
            trig = comp.evaluate(cfg, sleep_state="awake", online=True, thinking=False)
            self.assertIsNotNone(trig)
            self.assertEqual(trig["moment"], "game_started")
            self.assertIn("艾尔登法环", trig["intent"])
            comp.record_attempt()
            comp.record_spoken()
            self.assertEqual(comp.used_today, 1)

            # Budget persists across reload.
            reloaded = ProactiveCompanion(
                Path(td) / "proactive.json",
                rng=lambda: 0.0,
                clock=lambda: now_ts[0],
                now_dt=lambda: datetime(2026, 12, 13, 15, 0),
            )
            self.assertEqual(reloaded.used_today, 1)

            # After cooldown, game_ended fires naturally.
            now_ts[0] += 3600
            comp.update_activity({
                "private": False,
                "process": "chrome.exe",
                "label": "Bilibili",
                "category": "media",
                "idle_sec": 3,
                "duration_sec": 30,
                "session_key": "chrome:2",
                "recent_event": {
                    "kind": "ended",
                    "key": "elden:1",
                    "label": "艾尔登法环",
                    "category": "game",
                    "duration_sec": 2400,
                },
            })
            ended = comp.evaluate(cfg, sleep_state="awake", online=True, thinking=False)
            self.assertIsNotNone(ended)
            self.assertEqual(ended["moment"], "game_ended")


class TestReplyPlannerRouting(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.plugin = plugin_mod.CoopanionTakeover()
        self.api = _FakeAPI()
        self.plugin.config = plugin_mod.Settings(
            plugin=plugin_mod.PluginSettings(),
            bridge=plugin_mod.BridgeSettings(
                takeover_enabled=True,
                shared_key="k" * 16,
                target_qq="10001",
                target_session="sess-target",
            ),
            proactive=plugin_mod.ProactiveSettings(),
        )
        self.plugin.ctx = types.SimpleNamespace(
            api=self.api,
            gateway=_FakeGateway(),
            logger=_FakeLogger(),
            paths=types.SimpleNamespace(data_dir=Path(self._td.name)),
            call_capability=self._noop,
        )
        await self.plugin.on_load()
        self.plugin._maintenance.cancel()
        self.plugin._route = {
            "stream_id": "sess-target",
            "user_id": "10001",
            "account_id": "20002",
            "platform": "qq",
            "scope": "",
        }
        self.plugin._lease = plugin_mod.monotonic() + 60.0
        self.plugin._pet_env = {
            "hash": "h1",
            "figure": "demo",
            "body": "demo figure",
            "vocab": "微笑(smile), 招手(wave), 歪头(tilt)",
            "moves": "left / center / right",
        }

    async def asyncTearDown(self):
        await self.plugin.on_unload()
        self._td.cleanup()

    async def _noop(self, *args, **kwargs):
        return {"ok": True}

    async def test_pet_say_removed_from_planner_tools(self):
        self.assertNotIn("pet_say", plugin_mod.TOOLS)
        self.assertEqual(set(plugin_mod.TOOLS), {"pet_ask", "pet_move_to", "pet_quiet", "pet_act"})
        # Guard against accidentally decorating helper methods instead of planned().
        self.assertFalse(hasattr(plugin_mod.CoopanionTakeover._rewrite_pet_act_reply, "_component_meta"))
        self.assertEqual(
            plugin_mod.CoopanionTakeover.planned._component_meta[0],
            ("maisaka.planner.after_response",),
        )

    async def test_desktop_reply_pipeline_keeps_markers_for_pet_and_clean_text_for_history(self):
        # Simulate desktop message origin.
        msg_id = "coo:abc123"
        entry = {"kind": "message", "message_id": msg_id, "until": plugin_mod.monotonic() + 60.0, "handled": False}
        self.plugin._inputs_by_id[msg_id] = entry
        self.plugin._last_planner_origin = entry
        self.plugin._last_planner_origin_until = plugin_mod.monotonic() + 60.0

        # 1. Replyer gets desktop guidance + vocab.
        prep = await self.plugin.replyer_before_request(
            session_id="sess-target",
            reply_message_id=msg_id,
            reply_tool_args={},
            extra_prompt="",
        )
        self.assertEqual(prep["action"], "continue")
        extra = prep["modified_kwargs"]["extra_prompt"]
        self.assertIn("Coopanion 桌面气泡回复要求", extra)
        self.assertIn("微笑(smile)", extra)

        # 2. before_post_process strips markers for DB/history and disables splitter/typo.
        raw_reply = "【微笑, 招手】先歇五分钟吧<歪头>"
        post = await self.plugin.before_post_process(
            session_id="sess-target",
            reply_message_id=msg_id,
            reply_tool_args={},
            response=raw_reply,
            skip_post_process=False,
            enable_splitter=True,
            enable_chinese_typo=True,
        )
        mod = post["modified_kwargs"]
        self.assertEqual(mod["response"], "先歇五分钟吧")
        self.assertFalse(mod["enable_splitter"])
        self.assertFalse(mod["enable_chinese_typo"])

        # 3. before_send rewrites platform/scope to coopanion_desktop with raw script attached.
        outbound = {
            "session_id": "sess-target",
            "platform": "qq",
            "account_id": "20002",
            "scope": "",
            "processed_plain_text": "先歇五分钟吧",
            "message_info": {"additional_config": {}},
        }
        routed = await self.plugin.before_send(message=outbound, typing=True, set_reply=True)
        rm = routed["modified_kwargs"]["message"]
        self.assertEqual(rm["platform"], plugin_mod.DESKTOP_PLATFORM)
        self.assertEqual(rm["scope"], plugin_mod.DESKTOP_SCOPE)
        self.assertFalse(routed["modified_kwargs"]["typing"])
        self.assertFalse(routed["modified_kwargs"]["set_reply"])
        self.assertEqual(rm["message_info"]["additional_config"]["cateye_coo_script"], raw_reply)

        # 4. desktop_egress delivers raw_reply via native pet_say.
        egress = await self.plugin.desktop_egress(message=rm)
        self.assertTrue(egress["success"])
        native_calls = [c for c in self.api.calls if c[0].endswith("call") and c[1].get("command") == plugin_mod.NATIVE_COMMAND]
        self.assertEqual(len(native_calls), 1)
        self.assertRegex(native_calls[0][1]["args"]["id"], r"^native-[a-f0-9]{32}$")
        self.assertEqual(native_calls[0][1]["args"]["name"], "pet_say")
        self.assertEqual(native_calls[0][1]["args"]["args"]["script"], raw_reply)

    async def test_qq_reply_is_untouched(self):
        prep = await self.plugin.replyer_before_request(
            session_id="sess-target",
            reply_message_id="qq-msg-999",
            reply_tool_args={},
            extra_prompt="base",
        )
        self.assertEqual(prep, {"action": "continue"})

    async def test_touch_offline_aborts_never_leaks_to_qq(self):
        self.plugin._lease = 0.0
        touch_id = "coo:touch1"
        entry = {"kind": "touch", "message_id": touch_id, "until": plugin_mod.monotonic() + 60.0, "handled": False}
        self.plugin._inputs_by_id[touch_id] = entry
        prep = await self.plugin.replyer_before_request(
            session_id="sess-target",
            reply_message_id=touch_id,
            reply_tool_args={},
            extra_prompt="",
        )
        self.assertEqual(prep["action"], "abort")

    async def test_touch_allows_pet_act_and_reply_together_and_reorders(self):
        touch_id = "coo:touch-combo"
        alias = plugin_mod.display_id(touch_id)
        entry = {
            "kind": "touch", "message_id": touch_id,
            "until": plugin_mod.monotonic() + 60.0,
            "handled": False, "acted": False, "replied": False,
        }
        self.plugin._inputs[alias] = entry
        self.plugin._inputs_by_id[touch_id] = entry
        items = [{"item_type": "UserMessageItem", "parts": [{"type": "text", "text": f'<message msg_id="{alias}">被摸了</message>'}]}]
        tool_defs = [{"name": "wait"}, {"name": "reply"}, {"name": "pet_act"}, {"name": "pet_move_to"}]

        before = await self.plugin.planner(session_id="sess-target", items=items, tool_definitions=tool_defs)
        names = [d["name"] for d in before["modified_kwargs"]["tool_definitions"]]
        self.assertEqual(set(names), {"wait", "reply", "pet_act"})

        # Even if Planner emits reply before pet_act, planned() keeps both and places pet_act first.
        calls = [
            {"item_type": "FunctionCallItem", "meta": {}, "tool_call": {"call_id": "c1", "func_name": "reply", "args": {"chat_anlyze": "被摸了", "attach_emoji": "happy"}}},
            {"item_type": "FunctionCallItem", "meta": {}, "tool_call": {"call_id": "c2", "func_name": "pet_act", "args": {"actions": ["shy"]}}},
        ]
        after = await self.plugin.planned(session_id="sess-target", output_items=calls)
        out = after["modified_kwargs"]["output_items"]
        self.assertEqual([o["tool_call"]["func_name"] for o in out], ["pet_act", "reply"])
        self.assertEqual(out[1]["tool_call"]["args"]["after_reply"], "wait")
        self.assertNotIn("attach_emoji", out[1]["tool_call"]["args"])

    async def test_touch_sequential_pet_act_then_reply(self):
        touch_id = "coo:touch-seq"
        alias = plugin_mod.display_id(touch_id)
        entry = {
            "kind": "touch", "message_id": touch_id,
            "until": plugin_mod.monotonic() + 60.0,
            "handled": False, "acted": False, "replied": False,
        }
        self.plugin._inputs[alias] = entry
        items = [{"item_type": "UserMessageItem", "parts": [{"type": "text", "text": f'<message msg_id="{alias}">被戳了</message>'}]}]
        tool_defs = [{"name": "wait"}, {"name": "reply"}, {"name": "pet_act"}]

        # Step 1: pet_act only
        await self.plugin.planner(session_id="sess-target", items=items, tool_definitions=tool_defs)
        await self.plugin.planned(
            session_id="sess-target",
            output_items=[{"item_type": "FunctionCallItem", "meta": {}, "tool_call": {"call_id": "c1", "func_name": "pet_act", "args": {"actions": ["wave"]}}}],
        )
        # Step 2: reply must still be offered (pet_act removed to prevent loops)
        step2 = await self.plugin.planner(session_id="sess-target", items=items, tool_definitions=tool_defs)
        self.assertEqual({d["name"] for d in step2["modified_kwargs"]["tool_definitions"]}, {"wait", "reply"})

    async def test_normal_chat_reorders_pet_act_before_reply(self):
        msg_id = "coo:chat-combo"
        alias = plugin_mod.display_id(msg_id)
        entry = {
            "kind": "message", "message_id": msg_id,
            "until": plugin_mod.monotonic() + 60.0,
            "handled": False, "acted": False, "replied": False,
        }
        self.plugin._inputs[alias] = entry
        items = [{"item_type": "UserMessageItem", "parts": [{"type": "text", "text": f'<message msg_id="{alias}">早安</message>'}]}]
        tool_defs = [{"name": "wait"}, {"name": "reply"}, {"name": "pet_act"}]
        await self.plugin.planner(session_id="sess-target", items=items, tool_definitions=tool_defs)
        calls = [
            {"item_type": "FunctionCallItem", "meta": {}, "tool_call": {"call_id": "c1", "func_name": "reply", "args": {"chat_anlyze": "打招呼"}}},
            {"item_type": "FunctionCallItem", "meta": {}, "tool_call": {"call_id": "c2", "func_name": "pet_act", "args": {"actions": ["wave"]}}},
        ]
        after = await self.plugin.planned(session_id="sess-target", output_items=calls)
        self.assertEqual([o["tool_call"]["func_name"] for o in after["modified_kwargs"]["output_items"]], ["pet_act", "reply"])

    async def test_pet_act_with_reply_slot_end_to_end(self):
        touch_id = "coo:touch-choreo"
        alias = plugin_mod.display_id(touch_id)
        entry = {
            "kind": "touch", "message_id": touch_id,
            "until": plugin_mod.monotonic() + 60.0,
            "handled": False, "acted": False, "replied": False,
        }
        self.plugin._inputs[alias] = entry
        self.plugin._inputs_by_id[touch_id] = entry
        items = [{"item_type": "UserMessageItem", "parts": [{"type": "text", "text": f'<message msg_id="{alias}">被拎起放下</message>'}]}]
        tool_defs = [{"name": "wait"}, {"name": "reply"}, {"name": "pet_act"}]

        await self.plugin.planner(session_id="sess-target", items=items, tool_definitions=tool_defs)
        calls = [{
            "item_type": "FunctionCallItem",
            "meta": {"item_id": "i1"},
            "tool_call": {
                "call_id": "c1",
                "func_name": "pet_act",
                "args": {"actions": ["happy", "reply", "hop"]},
            },
        }]
        after = await self.plugin.planned(session_id="sess-target", output_items=calls)
        out = after["modified_kwargs"]["output_items"]
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["tool_call"]["func_name"], "reply")
        rargs = out[0]["tool_call"]["args"]
        self.assertTrue(rargs["chat_anlyze"])
        self.assertEqual(rargs["plugin_options"][plugin_mod.REPLY_EXT_FULL]["actions"], ["happy", "reply", "hop"])

        # Replyer gets choreography hint in extra_prompt.
        prep = await self.plugin.replyer_before_request(
            session_id="sess-target",
            reply_message_id=touch_id,
            reply_tool_args=rargs,
            extra_prompt="",
        )
        self.assertIn("前置动作 [happy] → 你的发言 → 后置动作 [hop]", prep["modified_kwargs"]["extra_prompt"])

        # before_post_process composes full script and keeps clean text for MaiBot history.
        post = await self.plugin.before_post_process(
            session_id="sess-target",
            reply_message_id=touch_id,
            reply_tool_args=rargs,
            response="别突然拎我呀<shy>",
            skip_post_process=False,
            enable_splitter=True,
            enable_chinese_typo=True,
        )
        self.assertEqual(post["modified_kwargs"]["response"], "别突然拎我呀")

        # before_send -> desktop_egress delivers 【happy】别突然拎我呀<shy>【hop】 to pet_say.
        outbound = {
            "session_id": "sess-target", "platform": "qq", "account_id": "20002", "scope": "",
            "processed_plain_text": "别突然拎我呀", "message_info": {"additional_config": {}},
        }
        routed = await self.plugin.before_send(message=outbound, typing=True, set_reply=True)
        rm = routed["modified_kwargs"]["message"]
        self.assertEqual(rm["message_info"]["additional_config"]["cateye_coo_script"], "【happy】别突然拎我呀<shy>【hop】")
        egress = await self.plugin.desktop_egress(message=rm)
        self.assertTrue(egress["success"])


if __name__ == "__main__":
    unittest.main()
