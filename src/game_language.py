"""Game-interface language support and centralized English OCR vocabulary.

The project's visual automation was calibrated on the Simplified Chinese game
interface.  This module keeps that canonical vocabulary unchanged while adding
three explicit modes:

* ``Auto`` (default): recognize Simplified Chinese exactly as before and also
  translate recognized English OCR words into the same canonical Chinese terms.
* ``Simplified Chinese``: disable English OCR translation entirely.
* ``English``: also enable English-only OCR fallbacks (for example login, map
  travel, training lists and daily menus) and fail closed where a flow still
  depends on uncalibrated Chinese template patches.

Translation happens on OCR text only.  It never clicks, changes key bindings,
reads account data or opens game menus.  Users can add extra mappings through
the global ``Extra English OCR Terms`` setting (one ``English = 中文`` per
line) while the built-in table stays in one place.
"""
from __future__ import annotations

import copy
import math
import re
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable

from src.config_options import (
    EXTRA_ENGLISH_OCR_TERMS_KEY,
    GAME_LANGUAGE_AUTO,
    GAME_LANGUAGE_CHOICES,
    GAME_LANGUAGE_EN,
    GAME_LANGUAGE_KEY,
    GAME_LANGUAGE_OPTION_NAME,
    GAME_LANGUAGE_ZH,
    game_language_option,
)


MODE_AUTO = "auto"
MODE_ZH = "zh"
MODE_EN = "en"

_MODE_MAP = {
    GAME_LANGUAGE_AUTO: MODE_AUTO,
    "auto": MODE_AUTO,
    "自动": MODE_AUTO,
    GAME_LANGUAGE_ZH: MODE_ZH,
    "simplified chinese": MODE_ZH,
    "simplifiedchinese": MODE_ZH,
    "zh": MODE_ZH,
    "zh_cn": MODE_ZH,
    "chinese": MODE_ZH,
    "简体中文": MODE_ZH,
    "简中": MODE_ZH,
    GAME_LANGUAGE_EN: MODE_EN,
    "english": MODE_EN,
    "en": MODE_EN,
    "en_us": MODE_EN,
    "英文": MODE_EN,
}

# Templates are calibrated for the Simplified Chinese UI.  English template
# directories are intentionally optional so future calibrated captures can be
# dropped in without changing the guard logic.
_ENGLISH_TEMPLATE_ROOT = Path(__file__).resolve().parent.parent / "assets" / "game_en"
_ENGLISH_TEMPLATE_LABELS = {
    "activity_navigation": "活动导航",
    "daily_templates": "日常页面",
    "training_templates": "历练页面",
    "hotel_templates": "希尔伯特旅馆",
    "coffee_templates": "咖啡工坊",
    "cardgame_templates": "红藤秘弈",
    "newspaper_templates": "每日发报",
    "tradeport_templates": "银河商港",
}

LOGIN_PROMPT_TEXTS = frozenset(("点击开始", "点击进入", "开始游戏"))


def _norm_key(value: Any) -> str:
    text = unicodedata.normalize("NFKC", "" if value is None else str(value))
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", "", text).casefold()


def _lookup_key(value: Any) -> str:
    key = _norm_key(value)
    return key.strip(".:;!?。！？，、,()[]【】\"'")


def normalize_mode(value: Any) -> str:
    """Return one of ``auto`` / ``zh`` / ``en``; unknown values fall back to Auto."""
    if isinstance(value, str):
        mapped = _MODE_MAP.get(value.strip().casefold())
        if mapped is None:
            mapped = _MODE_MAP.get(value.strip())
        if mapped:
            return mapped
    return MODE_AUTO


def language_config(task: Any = None) -> dict:
    """Read the global game-language config through public task/global APIs."""
    getter = getattr(task, "get_global_config", None)
    data = None
    if callable(getter):
        try:
            data = getter(game_language_option)
        except Exception:
            data = None
    if not isinstance(data, dict):
        try:
            from ok import og
            global_config = getattr(og, "global_config", None)
            if global_config is not None:
                data = global_config.get_config(game_language_option)
        except Exception:
            data = None
    if isinstance(data, dict):
        return data
    return dict(game_language_option.default_config)


def language_mode(task: Any = None, *, mode: Any = None, config: Any = None) -> str:
    """Resolve the effective game OCR language mode."""
    if mode is not None:
        return normalize_mode(mode)
    if isinstance(config, dict):
        if GAME_LANGUAGE_KEY in config:
            return normalize_mode(config.get(GAME_LANGUAGE_KEY))
        if "mode" in config:
            return normalize_mode(config.get("mode"))
    return normalize_mode(language_config(task).get(GAME_LANGUAGE_KEY, GAME_LANGUAGE_AUTO))


# ---------------------------------------------------------------------------
# Central English -> canonical Simplified Chinese vocabulary
# ---------------------------------------------------------------------------

_ALIASES: dict[str, str] = {}


def _add(canonical: str, *aliases: str) -> None:
    for alias in aliases:
        key = _lookup_key(alias)
        if key:
            _ALIASES[key] = canonical


def _add_plain(canonical: str, *aliases: str) -> None:
    """Add aliases without stripping punctuation (for keys ending in symbols)."""
    for alias in aliases:
        key = _norm_key(alias)
        if key:
            _ALIASES[key] = canonical


# Generic controls / popups.
_add("确认", "Confirm", "Confirm?", "Confirmation", "Yes")
_add("确定", "OK", "OK.")
_add("取消", "Cancel", "No", "Back")
_add("关闭", "Close", "Dismiss")
_add("继续", "Continue")
_add("跳过", "Skip")
_add("跳过剧情", "Skip Story", "Skip Dialogue", "Skip Cutscene", "Skip Animation",
     "Skip Story?", "Skip this story?", "Skip the story?", "Skip the current story?",
     "Are you sure you want to skip the story?", "Do you want to skip the story?",
     "Would you like to skip the story?")
_add("跳过Esc", "Skip Esc", "Esc Skip")
_add("确认跳过", "Confirm Skip")
_add("剧情梗概", "Story Summary", "Story Synopsis", "Story Recap", "Plot Summary")
_add("继续观看", "Continue Watching", "Keep Watching")
_add("点击空白区域关闭", "Click Blank Area to Close", "Click empty area to close",
     "Tap blank area to close")
_add("点击任意处继续", "Click Anywhere to Continue", "Tap Anywhere to Continue",
     "Click Anywhere to Close")
_add("点击空白处继续", "Click Blank Area to Continue", "Tap to Continue")
_add("继续对话", "Continue Dialogue", "Click to Continue", "Click to Advance",
     "Tap to Continue", "Next Line", "Continue Story", "Advance Dialogue")
_add("自动", "Auto", "Auto Play", "Auto-Play", "Auto Dialogue")
_add("对话记录", "Dialogue History", "Dialogue Log", "Story Log", "Dialogue Record",
     "History")
_add("对话历史", "Dialogue History")
_add("历史对话", "Dialogue History")
_add("回顾", "Review", "Recap")
_add("点击领取", "Click to Claim", "Click Claim", "Tap to Claim", "Claim Here")
_add("点击", "Click", "Tap")
_add("领取", "Claim", "Receive", "Collect")
_add("领取奖励", "Claim Reward", "Claim Rewards", "Collect Reward", "Collect Rewards")
_add("一键领取", "Claim All", "One-Click Claim", "Claim All Rewards")
_add("收取", "Collect", "Receive")
_add("一键收取", "Collect All", "One-Click Collect", "Claim All")
_add("领取全部", "Claim All", "Collect All")
_add("已领取", "Claimed", "Received", "Collected", "Already Claimed")
_add("待领取", "Pending Claim", "To Be Claimed", "Claimable", "Unclaimed")
_add("已签到", "Signed In", "Checked In", "Already Signed In")
_add("待签到", "Sign In", "Check In", "Sign-In")
_add("已获得", "Obtained", "Already Obtained", "Received")
_add("获得物品", "Items Obtained", "Item Obtained", "Obtain Items", "Items Received")
_add("剩余天数", "Remaining Days", "Days Remaining", "Days Left")
_add("模式切换", "Mode Switch", "Switch Mode", "Mode Change", "Change Mode")
_add("点击领取", "Click to Claim")
_add("提示", "Notice", "Notice?")
_add("战力", "Combat Power")
_add("难度", "Difficulty", "Level")
_add("退出", "Exit", "Quit", "Leave")
_add("退出游戏", "Exit Game", "Quit Game")
_add("退出战斗", "Exit Battle", "Leave Battle", "Quit Battle")
_add("返回", "Return", "Back")
_add("重新挑战", "Retry", "Try Again", "Challenge Again", "Retry Challenge")
_add("再来一次", "Retry", "Once Again", "Again", "Run Again")
_add("结算", "Settlement", "Settle", "Tally")
_add("开始", "Start", "Begin")
_add("开始战斗", "Start Battle", "Begin Battle", "Start Combat")
_add("快速编队", "Quick Team", "Quick Formation", "Auto Team")
_add("搭档", "Partner", "Partners")
_add("前往", "Go To", "Go", "Go-to", "Travel", "Navigate", "Proceed")
_add("快速移动", "Fast Travel", "Quick Travel", "Teleport")
_add("传送", "Teleport", "Fast Travel")
_add("追踪", "Track", "Track Quest")
_add("取消追踪", "Untrack", "Stop Tracking")
_add("地图", "Map")
_add("加载中", "Loading", "Loading...")
_add("正在加载", "Loading", "Loading now")
_add("背包", "Inventory", "Bag", "Items")
_add("使用", "Use")
_add("前往中", "In Progress", "Go To")
_add("进行中", "In Progress")
_add("已完成", "Completed", "Complete", "Finished", "Done")
_add("未完成", "Incomplete", "Not Completed")
_add("未解锁", "Locked", "Not Unlocked")
_add("解锁条件", "Unlock Condition", "Unlock Requirements")
_add("解锁", "Unlock")
_add("购买", "Buy", "Purchase")
_add("出售", "Sell")
_add("充值", "Top Up", "Recharge")
_add("交易", "Trade", "Exchange")
_add("放弃", "Abandon", "Give Up", "Decline")
_add("保留进度", "Keep Progress", "Save Progress")
_add("终止并结算", "Terminate and Settle", "Abort and Settle")
_add("续订客房", "Renew Room", "Book Again")
_add("恢复生命值", "Restore HP", "Heal", "Recover HP")
_add("推荐搭档", "Recommended Partner", "Recommended Partners")
_add("配置阵容", "Configure Lineup", "Set Lineup")
_add("选择角色", "Select Character", "Choose Character")
_add("登记入住", "Check In", "Register")
_add("选择一扇门", "Select a Door", "Choose a Door")
_add("选择一扇门进入下一房", "Select a door to enter the next room")
_add("应用推荐搭档", "Apply Recommended Partner", "Use Recommended Partners")
_add("与目标交互后开启战斗", "Interact with the objective to start battle")
_add("战斗胜利", "Battle Victory", "Victory")
_add("战斗失败", "Battle Defeat", "Defeat")
_add("挑战成功", "Challenge Success", "Challenge Completed")
_add("战斗", "Battle", "Combat")
_add("普通战斗", "Normal Battle")
_add("精英战斗", "Elite Battle")
_add("无伤战斗", "No-Damage Battle")
_add("首领战斗", "Boss Battle")
_add("商店", "Shop", "Store")
_add("补给商店", "Supply Shop", "Supply Store")
_add("休息", "Rest")
_add("恢复", "Recover", "Heal")
_add("治疗", "Heal", "Cure")
_add("事件", "Event")
_add("纪念品", "Souvenir", "Souvenirs")
_add("重塑", "Reshape", "Reforge")
_add("催化剂", "Catalyst")
_add("催化剂选择", "Catalyst Selection", "Select Catalyst")
_add("催化剂重塑", "Catalyst Reshape", "Reshape Catalyst")
_add("礼宾卡选择", "Concierge Card Selection", "Select Concierge Card")
_add("关闭卡牌词条提示", "Close Card Entry Tooltip", "Close Card Trait Tooltip")
_add("获得礼宾卡", "Obtained Concierge Card", "Concierge Card Obtained")
_add("关闭获得礼宾卡奖励卡", "Close Concierge Card Reward Card")
_add("关闭已获得奖励弹窗", "Close Obtained Reward Popup")
_add("住宿激励", "Lodging Incentive", "Stay Reward", "Accommodation Incentive")
_add("退房离店", "Check Out", "Check Out and Leave")
_add("住宿中止", "Stay Aborted", "Accommodation Aborted")
_add("住宿完成", "Stay Complete", "Accommodation Complete")
_add("探索结算", "Exploration Settlement")
_add("探索完成", "Exploration Complete")
_add("希尔伯特旅馆", "Hilbert Hotel", "Hilbert's Hotel")
_add("客房寻珍", "Room Treasure Hunt", "Room Search")
_add("辉煌岁月层级", "Glorious Years Tier", "Glorious Years")
_add("窃语与秘辛层级", "Whispers and Secrets Tier", "Whispers and Secrets")
_add("摩登时代层级", "Modern Times Tier", "Modern Times")
_add("待办事项", "Agenda", "To-Do List", "To Do List", "TODO", "Task List")
_add("侦探行令", "Detective Pass", "Truthfinder's Warrant", "Detective's Pass")
_add("阶段计划", "Stage Plan", "Phase Plan")
_add("城中大事", "City Events", "City Event")
_add("地产", "City Estate", "City Estates", "Estate", "Property", "Real Estate")
_add("城市地产", "City Estate", "City Estates", "City Property")
_add("地产协助", "Estate Assist", "City Estate Assist")
_add("协助", "Assist", "Assistance")
_add("前往万事公契栏", "Go to All-Purpose Contract Column", "Go to Common Contract Column")
_add("万事公契栏", "All-Purpose Contract Column", "Common Contract Column",
     "Universal Contract Column")
_add("万事公契", "All-Purpose Contract", "Common Contract")
_add("悬赏缉录", "Bounty Ledger", "Bounty Register", "Warrant Ledger", "Bounties")
_add("接取悬赏令", "Accept Warrant", "Take Bounty", "Accept Bounty")
_add("查看其他悬赏", "View Other Bounties", "View Other Warrants")
_add("追踪调查", "Track Investigation", "Investigate")
_add("追踪目标", "Tracked Target", "Track Objective")
_add("敌人预览", "Enemy Preview", "Enemies Preview")
_add("简化模式", "Simplified Mode")
_add("线索", "Clue", "Clues")
_add("召唤马匹", "Summon Mount", "Call Mount")
_add("功能轮盘", "Function Wheel", "Utility Wheel")
_add("缓行", "Walk", "Slow Walk")
_add("跳跃", "Jump")
_add("观察", "Observe")
_add("对话", "Talk", "Dialogue")
_add("宣战", "Declare War", "Challenge")
_add("结束观察", "End Observation", "Finish Observation")
_add("复苏", "Revive", "Resurrect")
_add("挑战", "Challenge")
_add("开始竞秘", "Start Duel", "Start Challenge")
_add("领取奖励", "Claim Rewards", "Claim Reward")
_add("胜利奖励", "Victory Reward", "Victory Rewards")
_add("秘密线索", "Secret Clue", "Secret Clues")
_add("竞秘成功", "Duel Victory", "Challenge Success")
_add("竞秘失败", "Duel Defeat", "Challenge Failed")
_add("红藤尽头", "Redvine End", "End of Redvine")
_add("红藤之末", "Redvine Finale", "Finale of Redvine")
_add("红藤秘弈", "Redvine Card Game", "Redvine Duel", "Redvine")
_add("关卡选择", "Stage Selection", "Select Stage")
_add("对手得分", "Opponent Score", "Enemy Score")
_add("剩余出牌次数", "Remaining Plays", "Plays Left")
_add("回合", "Round", "Turn")
_add("回合开始", "Round Start")
_add("跳过", "Skip")
_add("高亮", "Highlight")

# Main menu / daily-entry labels.
_add("历练", "Training", "Detective's Gauntlets", "Detective’s Gauntlets")
_add("日常筹备", "Daily Prep", "Daily Routine")
_add("潜质探索", "Potential Exploration")
_add("行装整顿", "Gear Upkeep", "Implement Overhaul")
_add("手法积累", "Method Mastery", "Technique Mastery")
_add("重案回顾", "Major Case Review", "Case Review")
_add("培养目标", "Training Goal", "Training Target")
_add("更换培养目标", "Change Training Goal", "Replace Training Goal",
     "Change Training Target")
_add("培养还需获取资源", "Resources Still Needed for Training",
     "Resources Needed for Training", "Training Resources Still Needed")
_add("通用材料", "General Materials", "General Material")
_add("阅历材料", "Experience Materials", "EXP Materials", "Experience Material")
_add("手法钻研材料", "Technique Materials", "Technique Study Materials",
     "Method Materials")
_add("城中漫游", "City Roaming", "City Roam")
_add("精力", "Stamina", "Vitality", "Energy")
_add("消耗", "Cost", "Consume", "Consumption")
_add("消耗:", "Cost:", "Cost：")
_add("拥有", "Owned", "Have")
_add("道具详情", "Item Details", "Item Detail")
_add("已拥有", "Owned", "Already Owned")
_add("稳定剂", "Stabilizer", "Stabilizers")
_add("精力补充", "Stamina Refill", "Stamina Restore", "Vitality Refill")
_add("兑换次数:", "Exchange Count:", "Exchange count:", "Exchange Times:")
_add("本周可收取奖励次数:", "Weekly Reward Chances Left:", "Weekly Rewards Left:",
     "Weekly Reward Attempts Left:", "Weekly Reward Chances:")
_add("已达本周经验上限", "Weekly EXP limit reached", "Weekly EXP cap reached",
     "Reached weekly EXP limit", "Weekly experience limit reached")
_add("本周经验上限:", "Weekly EXP Cap:", "Weekly EXP Limit:")
_add("剩余", "Remaining", "Left")
_add("已完成", "Completed", "Complete")
_add("战斗", "Battle", "Combat")

# Training dungeon names (from Els v0.2.29 gauntlet_text.py, verified English UI).
_add("实战锻炼", "Combat Training")
_add("动机分析", "Motive Analysis")
_add("资金筹集", "Funds Gathering")
_add("燃烧实验", "Experimentum Ignis")
_add("凝结实验", "Experimentum Glaciei")
_add("电激实验", "Experimentum Fulminis")
_add("重力实验", "Experimentum Gravitatis")
_add("辐射实验", "Experimentum Radiationis")
_add("纯化实验", "Experimentum Albi")
_add("腐化实验", "Experimentum Ferruginis")
_add("英雄的道路", "Hero's Path", "Hero’s Path")
_add("护卫的刚韧", "Guardian's Resilience", "Guardian’s Resilience")
_add("凶手的执意", "Outlaw's Determination", "Outlaw’s Determination")
_add("亡者的谕示", "Victim's Decree", "Victim’s Decree")
_add("救星的援手", "Saviour's Aid", "Saviour’s Aid", "Savior's Aid", "Savior’s Aid")
_add("证人的裁决", "Witness's Verdict", "Witness’s Verdict")
_add("狼王的狩猎", "Wolf King's Hunt", "Wolf King’s Hunt")
_add("督察的管制", "Superintendence")
_add("乱党的骚动", "Rebels' Turmoil", "Rebels’ Turmoil")
_add("滚石的炮火", "Stonefall Artillery")
_add("异国的挑战", "Foreign Challenge")
_add("骑士的决斗", "Knightly Joust")
_add("飞驰的灯影", "Fleeting Lamplight")
_add("逃犯的计谋", "The Fugitive's Ploy", "The Fugitive’s Ploy")
_add("永恒与瞬息", "The Eternal and the Ephemeral")
_add("告别与焚毁", "Farewells and Cinders")

# City Roaming task copy verified English (Els v0.2.29).
_add("累计消耗150点精力", "Spend a total of 150 Vitality.", "Spend a total of 150 Vitality")
_add("领取1次房产证券", "Claim Stocks 1 times.", "Claim Stocks 1 times")
_add("dialogues", "Dialogues")
_add("登录", "Login", "Log In", "Sign In")
_add("当前", "Current")
_add("查看", "View")
_add("查看其他悬赏", "View Other Bounties")

# OCR often splits words; also cache a direct lowercase alias for tokens.
_add("历练", "Detective’s Gauntlets")
_add("侦探行令", "Truthfinder’s Warrant", "Truthfinder's Warrant")
_add("跳过剧情", "SkipStory", "SkipDialogue", "SkipCutscene", "SkipAnimation")
_add("确认跳过", "ConfirmSkip")
_add("跳过Esc", "SkipEsc", "EscSkip")
_add("继续对话", "ContinueDialogue", "ClickToContinue", "TapToContinue", "NextLine")
_add("自动", "AutoPlay", "AutoDialogue")
_add("对话记录", "DialogueHistory", "DialogueLog", "StoryLog")
_add("剧情梗概", "StorySummary", "StorySynopsis", "StoryRecap", "PlotSummary")
_add("继续观看", "ContinueWatching", "KeepWatching")
_add("点击空白区域关闭", "ClickBlankAreaToClose")
_add("点击空白处继续", "ClickBlankAreaToContinue")
_add("点击任意处继续", "ClickAnywhereToContinue")
_add("点击领取", "ClickToClaim")
_add("模式切换", "ModeSwitch", "SwitchMode")
_add("剩余天数", "RemainingDays", "DaysRemaining")
_add("快速移动", "FastTravel")
_add("前往", "GoTo")
_add("确认", "Confirm")
_add("取消", "Cancel")
_add("点击开始", "Click to Start", "Click To Start", "CLICK TO START",
     "Click to Enter", "Click To Enter", "Tap to Start", "Press Any Key")
_add("开始游戏", "Start Game", "Enter Game")

# Story-risk / recharge words (kept centralized for negative checks).
_add("支付", "Pay", "Payment")
_add("付费", "Pay", "Paid")
_add("充值", "Top Up", "Recharge", "Top-up")
_add("购买", "Buy", "Purchase")
_add("消耗", "Consume", "Spend", "Cost")
_add("解锁", "Unlock")
_add("兑换", "Redeem", "Exchange")
_add("删除", "Delete")
_add("重置", "Reset")
_add("不可撤销", "Irreversible", "Cannot Be Undone")


class _RegexRule:
    def __init__(self, pattern: str, replace):
        self.pattern = re.compile(pattern, re.IGNORECASE)
        self.replace = replace

    def apply(self, key: str):
        match = self.pattern.fullmatch(key)
        if not match:
            return None
        return self.replace(match)


def _reward_option(match):
    number = match.group("num")
    groups = match.groupdict()
    double = groups.get("double") or groups.get("double2")
    if double:
        return f"x{number}获取2倍奖励"
    return f"x{number}获取奖励"


_RULES = (
    _RegexRule(
        r"weeklyrewardchancesleft:?(?P<num>[0-9]{1,2})/3",
        lambda m: f"本周可收取奖励次数:{m.group('num')}/3",
    ),
    _RegexRule(
        r"weeklyreward(?:attempts)?left:?(?P<num>[0-9]{1,2})/3",
        lambda m: f"本周可收取奖励次数:{m.group('num')}/3",
    ),
    _RegexRule(
        r"claim(?:ing)?(?P<double>2x|double)?(?:reward)?\(?x(?P<num>[0-9]{2,3})\)?(?P<double2>2x|double)?",
        _reward_option,
    ),
    _RegexRule(
        r"(?:claim(?:ing)?\s+)?2x\s*(?:reward\s*)?\(?x(?P<num>[0-9]{2,3})\)?",
        lambda m: f"x{m.group('num')}获取2倍奖励",
    ),
    _RegexRule(
        r"x(?P<num>[0-9]{2,3})\)?(?:claim(?:reward)?|rewardclaim)?(?P<double>2x|double)?",
        _reward_option,
    ),
    _RegexRule(
        r"(?:stamina|vitality|energy):?(?P<num>[0-9]{1,3})/(?P<total>[0-9]{1,3})\+?",
        lambda m: f"精力{m.group('num')}/{m.group('total')}",
    ),
    _RegexRule(
        r"(?:cost|consume|consumption):?(?P<num>[0-9]{1,3})",
        lambda m: f"消耗:{m.group('num')}",
    ),
    _RegexRule(
        r"(?:stamina|vitality)\s*cost:?(?P<num>[0-9]{1,3})",
        lambda m: f"消耗:{m.group('num')}",
    ),
    _RegexRule(
        r"progress:?(?P<num>[0-9]{1,3})/(?P<total>[0-9]{1,3})",
        lambda m: f"进度{m.group('num')}/{m.group('total')}",
    ),
    _RegexRule(
        r"defeatall(?:enemies)?:?(?P<num>[0-9]{1,2})/(?P<total>[0-9]{1,2})",
        lambda m: f"击败所有敌人:{m.group('num')}/{m.group('total')}",
    ),
    _RegexRule(
        r"consume1stabilizertorestore60stamina",
        lambda m: "消耗1稳定剂补充60精力",
    ),
    _RegexRule(
        r"exchange(?:count|times):?(?P<num>[0-9]{1,2})",
        lambda m: f"兑换次数:{m.group('num')}",
    ),
    _RegexRule(
        r"remainingdays:?(?P<num>[0-9]{1,2})",
        lambda m: f"剩余天数:{m.group('num')}",
    ),
    _RegexRule(
        r"(?P<name>.+?)(?P<roman>VIII|VII|III|IV|VI|II|V|I)",
        lambda m: _detail_title(m.group("name"), m.group("roman")),
    ),
)


def _detail_title(name: str, roman: str):
    canonical = _ALIASES.get(_lookup_key(name)) or _ALIASES.get(_norm_key(name))
    if not canonical:
        return None
    tier = {
        "I": "一", "II": "二", "III": "三", "IV": "四",
        "V": "五", "VI": "六", "VII": "七", "VIII": "八",
    }.get(roman.upper())
    if not tier:
        return None
    return f"{canonical}·{tier}阶"


def parse_extra_terms(raw: Any) -> dict[str, str]:
    """Parse ``English = 中文`` lines from the global extra-terms setting."""
    result: dict[str, str] = {}
    if not isinstance(raw, str) or not raw.strip():
        return result
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        pieces = None
        for separator in ("=>", "->", "=", "＝"):
            if separator in line:
                pieces = line.split(separator, 1)
                break
        if pieces is None:
            continue
        left, right = pieces[0].strip(), pieces[1].strip()
        key = _lookup_key(left)
        if key and right:
            result[key] = right
    return result


def extra_overrides(task: Any = None, *, config: Any = None, raw: Any = None) -> dict[str, str]:
    if raw is not None:
        return parse_extra_terms(raw)
    if isinstance(config, dict) and EXTRA_ENGLISH_OCR_TERMS_KEY in config:
        return parse_extra_terms(config.get(EXTRA_ENGLISH_OCR_TERMS_KEY))
    data = language_config(task)
    return parse_extra_terms(data.get(EXTRA_ENGLISH_OCR_TERMS_KEY))


def _translate_lookup(key: str, extra: dict[str, str]) -> str | None:
    if not key:
        return None
    if key in extra:
        return extra[key]
    if key in _ALIASES:
        return _ALIASES[key]
    # Some English labels arrive with a trailing period/comma stripped only
    # after OCR normalization; try both forms.
    stripped = key.strip(".:;!?。！？，、,()[]【】\"'")
    if stripped != key:
        if stripped in extra:
            return extra[stripped]
        if stripped in _ALIASES:
            return _ALIASES[stripped]
    for rule in _RULES:
        replaced = rule.apply(key)
        if replaced is not None:
            return replaced
    return None


def canonicalize_text(
    text: Any,
    *,
    mode: Any = MODE_AUTO,
    overrides: dict[str, str] | None = None,
) -> str:
    """Translate one English OCR string into the canonical Chinese vocabulary.

    Chinese and unknown strings are returned unchanged.  ``zh`` mode disables
    translation; ``auto`` and ``en`` both translate recognized English words.
    """
    if not isinstance(text, str) or not text:
        return "" if text is None else str(text)
    resolved = normalize_mode(mode)
    if resolved == MODE_ZH:
        return text
    key = _norm_key(text)
    if not key:
        return text
    extra = overrides or {}
    translated = _translate_lookup(key, extra)
    if translated is None:
        # Exact lookup with trailing punctuation removed.
        translated = _translate_lookup(_lookup_key(text), extra)
    return translated if translated is not None else text


def canonicalize_text_for_task(
    text: Any,
    task: Any = None,
    *,
    mode: Any = None,
    config: Any = None,
) -> str:
    resolved = language_mode(task, mode=mode, config=config)
    if resolved == MODE_ZH:
        return "" if text is None else str(text)
    overrides = extra_overrides(task, config=config)
    return canonicalize_text(text, mode=resolved, overrides=overrides)


def canonicalize_joined_text(text: Any) -> str:
    """Normalize a joined OCR reward-option string after per-word translation."""
    if not isinstance(text, str) or not text:
        return "" if text is None else str(text)
    key = _norm_key(text)
    if not key:
        return text
    # Already canonical.
    if re.fullmatch(r"x\d{2,3}获取(?:2倍)?奖励", key):
        return key
    # English joined phrase that survived per-box translation.
    direct = _translate_lookup(key, {})
    if direct is not None:
        return direct
    double = any(marker in key for marker in ("2倍", "双倍", "2x", "double"))
    clean = key.replace("2x", "").replace("double", "").replace("2倍", "").replace("双倍", "")
    # Chinese per-box translation joined in any order, e.g. 领取奖励x60.
    x_match = re.search(r"x([0-9]{2,3})", clean)
    if x_match and ("获取奖励" in clean or "领取奖励" in clean or "奖励" in clean):
        return f"x{x_match.group(1)}获取{'2倍' if double else ''}奖励"
    # English order variants that may be split into separate OCR boxes.
    if x_match and ("claim" in clean or "reward" in clean or "get" in clean):
        return f"x{x_match.group(1)}获取{'2倍' if double else ''}奖励"
    return text


def _clone_box(box: Any, translated: str, original: str):
    try:
        copied = copy.copy(box)
    except Exception:
        return box
    try:
        if hasattr(copied, "name") or not hasattr(copied, "text"):
            setattr(copied, "name", translated)
        if hasattr(copied, "text"):
            setattr(copied, "text", translated)
        try:
            setattr(copied, "original_name", original)
        except Exception:
            pass
        return copied
    except Exception:
        return box


def translate_ocr_boxes(
    boxes: Iterable[Any] | None,
    task: Any = None,
    *,
    mode: Any = None,
    config: Any = None,
    overrides: dict[str, str] | None = None,
):
    """Return OCR boxes with English names translated to canonical Chinese.

    Unchanged boxes are returned as the original objects.  Changed boxes keep
    their coordinates/confidence and expose ``original_name`` for diagnostics.
    """
    if boxes is None:
        return boxes
    resolved = language_mode(task, mode=mode, config=config)
    if resolved == MODE_ZH:
        return boxes
    if overrides is None:
        overrides = extra_overrides(task, config=config)
    result = []
    for box in boxes:
        raw = getattr(box, "name", None)
        if not isinstance(raw, str):
            raw = getattr(box, "text", None)
        if not isinstance(raw, str) or not raw:
            result.append(box)
            continue
        translated = canonicalize_text(raw, mode=resolved, overrides=overrides)
        if translated == raw:
            result.append(box)
        else:
            result.append(_clone_box(box, translated, raw))
    if isinstance(boxes, tuple):
        return tuple(result)
    return result


def canonical_ocr_rows(boxes: Iterable[Any] | None, task: Any = None, *,
                       mode: Any = None, config: Any = None) -> list[tuple[str, int, int]]:
    """Translate boxes and return ``(text, center_x, center_y)`` rows."""
    translated = translate_ocr_boxes(boxes, task, mode=mode, config=config)
    rows = []
    for box in translated or ():
        text = getattr(box, "name", None) or getattr(box, "text", None) or ""
        try:
            cx = float(getattr(box, "x", 0.0)) + float(getattr(box, "width", 0.0)) / 2.0
            cy = float(getattr(box, "y", 0.0)) + float(getattr(box, "height", 0.0)) / 2.0
        except (TypeError, ValueError):
            continue
        if math.isfinite(cx) and math.isfinite(cy):
            rows.append((str(text), round(cx), round(cy)))
    return rows


def english_ocr_enabled(task: Any = None, *, mode: Any = None, config: Any = None) -> bool:
    """True when OCR text should translate English words (Auto or English)."""
    return language_mode(task, mode=mode, config=config) in (MODE_AUTO, MODE_EN)


def english_ocr_fallback_enabled(task: Any = None, *, mode: Any = None,
                                 config: Any = None) -> bool:
    """True only when the user explicitly selected English OCR fallbacks."""
    return language_mode(task, mode=mode, config=config) == MODE_EN


def config_mode(config: Any) -> str:
    """Resolve a language mode from a plain config dict or executor global config."""
    if isinstance(config, dict):
        if GAME_LANGUAGE_KEY in config:
            return normalize_mode(config.get(GAME_LANGUAGE_KEY))
        return MODE_AUTO
    getter = getattr(config, "get_config", None)
    if callable(getter):
        try:
            data = getter(game_language_option)
            if isinstance(data, dict):
                return normalize_mode(data.get(GAME_LANGUAGE_KEY))
        except Exception:
            pass
    return MODE_AUTO


def template_ready(area: str) -> bool:
    """Whether calibrated English template assets exist for an area."""
    folder = _ENGLISH_TEMPLATE_ROOT / area
    try:
        if not folder.is_dir():
            return False
        return any(path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".npz"}
                   for path in folder.iterdir())
    except OSError:
        return False


def english_template_block(task: Any = None, area: str = "") -> str | None:
    """Fail-closed reason when explicit English mode lacks calibrated templates."""
    if not english_ocr_fallback_enabled(task):
        return None
    if template_ready(area):
        return None
    label = _ENGLISH_TEMPLATE_LABELS.get(area, area or "该流程")
    return (
        f"英文游戏界面：{label}仍依赖简体中文模板，缺少已校准的英文模板"
        f"（assets/game_en/{area}），已停止且未发送输入。"
    )


def contains_login_prompt(texts: Iterable[str]) -> bool:
    for raw in texts:
        text = _norm_key(raw)
        if any(prompt in text for prompt in LOGIN_PROMPT_TEXTS):
            return True
    return False


def parse_executor_ocr_raw(raw: Any) -> list[str]:
    """Extract text strings from common OCR engine result shapes."""
    texts: list[str] = []
    if raw is None:
        return texts
    if isinstance(raw, str):
        value = raw.strip()
        return [value] if value else texts
    if isinstance(raw, dict):
        value = raw.get("text") or raw.get("name")
        if isinstance(value, str) and value.strip():
            return [value]
        return texts
    name = getattr(raw, "name", None) or getattr(raw, "text", None)
    if isinstance(name, str) and name.strip():
        return [name]
    if isinstance(raw, (list, tuple)):
        # (text, score) recognition pair, or [polygon, "text"].
        if (len(raw) == 2 and isinstance(raw[0], str)
                and isinstance(raw[1], (int, float))):
            value = raw[0].strip()
            return [value] if value else texts
        if (len(raw) == 2 and isinstance(raw[1], str)
                and isinstance(raw[0], (list, tuple))):
            value = raw[1].strip()
            return [value] if value else texts
        for item in raw:
            texts.extend(parse_executor_ocr_raw(item))
    return texts

def executor_language_mode(executor: Any) -> str:
    """Read the game language from an executor's global config without raising."""
    if executor is None:
        return MODE_AUTO
    getter = getattr(executor, "get_global_config", None)
    if callable(getter):
        try:
            data = getter(game_language_option)
            if isinstance(data, dict):
                return normalize_mode(data.get(GAME_LANGUAGE_KEY))
        except Exception:
            pass
    mode = config_mode(getattr(executor, "global_config", None))
    if mode != MODE_AUTO:
        return mode
    try:
        from ok import og
        global_config = getattr(og, "global_config", None)
        if global_config is not None:
            data = global_config.get_config(game_language_option)
            if isinstance(data, dict):
                return normalize_mode(data.get(GAME_LANGUAGE_KEY))
    except Exception:
        pass
    return MODE_AUTO


def executor_ocr_texts(executor: Any, frame: Any) -> list[str] | None:
    """Read canonical OCR texts from one frame via the executor's public OCR API."""
    if executor is None or frame is None:
        return None
    try:
        ocr_lib = getattr(executor, "ocr_lib", None)
        if not callable(ocr_lib):
            return None
        engine = ocr_lib("default")
        ocr = getattr(engine, "ocr", None)
        if not callable(ocr):
            return None
        raw = ocr(frame)
    except Exception:
        return None
    mode = executor_language_mode(executor)
    if mode == MODE_ZH:
        return None
    data = None
    try:
        global_config = getattr(executor, "global_config", None)
        if global_config is not None:
            data = global_config.get_config(game_language_option)
    except Exception:
        data = None
    overrides = parse_extra_terms((data or {}).get(EXTRA_ENGLISH_OCR_TERMS_KEY, ""))
    return [canonicalize_text(text, mode=mode, overrides=overrides)
            for text in parse_executor_ocr_raw(raw)]


def find_executor_login_box(executor: Any, frame: Any):
    """Return a lightweight login match when English OCR detects the prompt."""
    if executor_language_mode(executor) != MODE_EN:
        return None
    texts = executor_ocr_texts(executor, frame)
    if not texts or not contains_login_prompt(texts):
        return None
    return SimpleNamespace(confidence=0.0, name="english_login_prompt")


__all__ = [
    "GAME_LANGUAGE_KEY",
    "GAME_LANGUAGE_OPTION_NAME",
    "GAME_LANGUAGE_CHOICES",
    "MODE_AUTO",
    "MODE_EN",
    "MODE_ZH",
    "canonical_ocr_rows",
    "canonicalize_joined_text",
    "canonicalize_text",
    "canonicalize_text_for_task",
    "config_mode",
    "contains_login_prompt",
    "english_ocr_enabled",
    "english_ocr_fallback_enabled",
    "english_template_block",
    "executor_language_mode",
    "executor_ocr_texts",
    "extra_overrides",
    "find_executor_login_box",
    "language_config",
    "language_mode",
    "normalize_mode",
    "parse_executor_ocr_raw",
    "parse_extra_terms",
    "template_ready",
    "translate_ocr_boxes",
]
