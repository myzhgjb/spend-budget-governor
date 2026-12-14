"""spend-budget-governor —— 多 Agent 预算治理与成本归因。

灵感来自 Hacker News 上的 Show HN: Cubebot (github.com/vicotrbb, HN item 50704614)：
每个 agent 有自己的身份、独立的 spend 追踪，无限自主在生产中无用，需要 per-agent 授权与预算约束。
本项目用纯标准库重写了一个功能聚焦的"预算治理器"：为一组 Agent 分配预算，记录每笔 LLM/工具
调用成本，实时核算剩余额度，超额时按策略熔断（拒绝继续调用），并提供成本归因报告（按 agent /
按模型 / 按时间），帮助定位成本黑洞。零第三方依赖。

设计取舍：熔断是"预防性"的——在调用前用 would_exceed 预估，超额直接拒绝，而不是花完再拦；
这样成本不会失控。所有金额用"毫"(1 元 = 1000 毫)整数存储，避免浮点误差累积。

额外提供 adjust_budget（调整上限）、alerts（告警列表）、events_for（事件过滤）、
affordable_calls（剩余额度可支撑次数）等能力，便于把治理器接入真实的 Agent 运行时。
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum

MILLI = 1000  # 1 元 = 1000 毫


def to_milli(yuan: float) -> int:
    """元 -> 毫（整数），避免浮点误差。"""
    return int(round(yuan * MILLI))


def to_yuan(milli: int) -> float:
    return round(milli / MILLI, 3)


class SpendStatus(Enum):
    OK = "ok"
    NEAR_LIMIT = "near_limit"   # 达到阈值比例
    BLOCKED = "blocked"         # 预算耗尽，熔断


@dataclass
class CostEvent:
    """一笔成本事件。"""
    id: str
    agent: str
    model: str
    kind: str          # llm / tool
    amount_milli: int
    at: float = 0.0
    note: str = ""


@dataclass
class AgentBudget:
    """单个 Agent 的预算账户。"""
    agent: str
    limit_milli: int
    spent_milli: int = 0
    warn_ratio: float = 0.8
    active: bool = True

    def remaining(self) -> int:
        return self.limit_milli - self.spent_milli

    def usage(self) -> float:
        return round(self.spent_milli / self.limit_milli, 4) if self.limit_milli else 0.0

    def status(self) -> SpendStatus:
        if not self.active or self.remaining() <= 0:
            return SpendStatus.BLOCKED
        if self.usage() >= self.warn_ratio:
            return SpendStatus.NEAR_LIMIT
        return SpendStatus.OK


@dataclass
class ChargeResult:
    """一次计费尝试的结果。"""
    ok: bool
    status: SpendStatus
    reason: str
    amount_milli: int = 0


class SpendGovernor:
    """预算治理器：预算分配、预防性熔断、计费、成本归因。"""

    def __init__(self) -> None:
        self.budgets: dict[str, AgentBudget] = {}
        self.events: list[CostEvent] = []
        self._default_limit = to_milli(10.0)
        self._seq = 0

    def set_budget(self, agent: str, limit_yuan: float,
                   warn_ratio: float = 0.8) -> AgentBudget:
        b = AgentBudget(agent=agent, limit_milli=to_milli(limit_yuan),
                        warn_ratio=warn_ratio)
        self.budgets[agent] = b
        return b

    def would_exceed(self, agent: str, amount_yuan: float) -> bool:
        """预估：本次花费是否会超预算（预防性熔断的核心）。"""
        b = self.budgets.get(agent)
        if b is None or not b.active:
            return True
        return to_milli(amount_yuan) > b.remaining()

    def charge(self, agent: str, amount_yuan: float, model: str = "gpt-4o",
               kind: str = "llm", note: str = "") -> ChargeResult:
        """计费：超预算则拒绝，不产生事件。"""
        b = self.budgets.get(agent)
        if b is None:
            return ChargeResult(False, SpendStatus.BLOCKED, f"Agent '{agent}' 未分配预算")
        if self.would_exceed(agent, amount_yuan):
            return ChargeResult(False, SpendStatus.BLOCKED,
                                f"预算熔断：{agent} 剩余 {to_yuan(b.remaining())} 元，"
                                f"本次需 {amount_yuan} 元")
        amt = to_milli(amount_yuan)
        b.spent_milli += amt
        self._seq += 1
        self.events.append(CostEvent(
            id=f"E{self._seq:04d}", agent=agent, model=model, kind=kind,
            amount_milli=amt, at=time.time(), note=note,
        ))
        return ChargeResult(True, b.status(), "计费成功", amt)

    def adjust_budget(self, agent: str, new_limit_yuan: float) -> bool:
        """调整预算上限（不得低于已花费），返回是否成功。"""
        b = self.budgets.get(agent)
        if b is None:
            return False
        new_limit = to_milli(new_limit_yuan)
        if new_limit < b.spent_milli:
            return False
        b.limit_milli = new_limit
        return True

    def alerts(self) -> list[str]:
        """列出当前处于告警/熔断状态的 Agent。"""
        out = []
        for name, b in self.budgets.items():
            if b.status() == SpendStatus.NEAR_LIMIT:
                out.append(f"{name} 使用率 {b.usage():.0%}，接近预算上限")
            elif b.status() == SpendStatus.BLOCKED:
                out.append(f"{name} 预算已熔断")
        return out

    def events_for(self, agent: str | None = None, kind: str | None = None,
                   model: str | None = None) -> list[CostEvent]:
        """按条件过滤成本事件。"""
        out = self.events
        if agent is not None:
            out = [e for e in out if e.agent == agent]
        if kind is not None:
            out = [e for e in out if e.kind == kind]
        if model is not None:
            out = [e for e in out if e.model == model]
        return out

    def forecast(self, agent: str, calls: int, avg_yuan: float) -> int:
        """预测未来 N 次调用的总成本（毫）。"""
        return calls * to_milli(avg_yuan)

    def affordable_calls(self, agent: str, avg_yuan: float) -> int:
        """按平均单次成本，预算还能支撑多少次调用。"""
        b = self.budgets.get(agent)
        if b is None or avg_yuan <= 0:
            return 0
        return b.remaining() // to_milli(avg_yuan)

    def pause(self, agent: str) -> bool:
        """暂停某 agent（拒绝后续计费）。"""
        b = self.budgets.get(agent)
        if b is None:
            return False
        b.active = False
        return True

    def resume(self, agent: str) -> bool:
        b = self.budgets.get(agent)
        if b is None:
            return False
        b.active = True
        return True

    def total_spent(self) -> int:
        return sum(b.spent_milli for b in self.budgets.values())

    def by_agent(self) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for e in self.events:
            out[e.agent] += e.amount_milli
        return dict(out)

    def by_model(self) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for e in self.events:
            out[e.model] += e.amount_milli
        return dict(out)

    def by_kind(self) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for e in self.events:
            out[e.kind] += e.amount_milli
        return dict(out)

    def top_spenders(self, n: int = 3) -> list[tuple[str, float]]:
        rows = [(a, to_yuan(v)) for a, v in self.by_agent().items()]
        return sorted(rows, key=lambda x: -x[1])[:n]

    def reset_spent(self, agent: str) -> bool:
        """重置某 Agent 的已花费（预算周期滚动时用），不清空历史事件。"""
        b = self.budgets.get(agent)
        if b is None:
            return False
        b.spent_milli = 0
        return True

    def total_limit(self) -> int:
        """所有 Agent 的预算上限总和（毫）。"""
        return sum(b.limit_milli for b in self.budgets.values())

    def global_usage(self) -> float:
        """全局预算使用率。"""
        limit = self.total_limit()
        return round(self.total_spent() / limit, 4) if limit else 0.0

    def report(self) -> str:
        """成本归因报告（人类可读）。"""
        lines = ["=" * 56, " 成本归因报告", "=" * 56]
        lines.append(f"{'Agent':<16}{'预算':>8}{'已用':>8}{'使用率':>8}{'状态':>10}")
        for name, b in sorted(self.budgets.items()):
            lines.append(f"{name:<16}{to_yuan(b.limit_milli):>8.2f}"
                         f"{to_yuan(b.spent_milli):>8.2f}{b.usage():>9.0%}"
                         f"{b.status().value:>12}")
        lines.append("-" * 56)
        lines.append(f"总支出：{to_yuan(self.total_spent())} 元 / 事件数：{len(self.events)}")
        lines.append("按模型：" + "  ".join(
            f"{m}={to_yuan(v)}元" for m, v in
            sorted(self.by_model().items(), key=lambda x: -x[1])))
        lines.append("按类型：" + "  ".join(
            f"{k}={to_yuan(v)}元" for k, v in self.by_kind().items()))
        lines.append("成本 Top：" + "  ".join(
            f"{a}={v}元" for a, v in self.top_spenders()))
        return "\n".join(lines)


def demo() -> None:
    print("=" * 64)
    print(" spend-budget-governor · 多 Agent 预算治理演示")
    print("=" * 64)
    gov = SpendGovernor()
    gov.set_budget("researcher", limit_yuan=1.0, warn_ratio=0.6)
    gov.set_budget("coder", limit_yuan=2.0, warn_ratio=0.8)
    gov.set_budget("reviewer", limit_yuan=0.5, warn_ratio=0.8)

    print("\n[1] 正常计费")
    for agent, amt, model, kind in [
        ("researcher", 0.30, "gpt-4o", "llm"),
        ("researcher", 0.40, "gpt-4o", "llm"),
        ("coder", 0.50, "deepseek-v4-pro", "llm"),
        ("coder", 0.20, "deepseek-flash", "tool"),
        ("reviewer", 0.10, "gpt-4o-mini", "llm"),
    ]:
        r = gov.charge(agent, amt, model, kind)
        print(f"  {agent:<10} {amt:>5.2f}元 -> {r.ok} [{r.status.value}] {r.reason}")

    print("\n[2] 预防性熔断：researcher 只剩 0.30 元，尝试花 0.50 元")
    r = gov.charge("researcher", 0.50, "gpt-4o")
    print(f"  {r.ok} [{r.status.value}] {r.reason}")

    print("\n[3] 未分配预算的 Agent")
    r = gov.charge("stranger", 0.10)
    print(f"  {r.ok} [{r.status.value}] {r.reason}")

    print("\n[4] 暂停 / 恢复 coder")
    print(f"  暂停={gov.pause('coder')} 状态={gov.budgets['coder'].status().value}")
    print(f"  恢复={gov.resume('coder')} 状态={gov.budgets['coder'].status().value}")

    print("\n[5] 预算告警")
    for a in gov.alerts():
        print("  " + a)

    print("\n[6] 剩余额度可支撑调用次数（按每次 0.1 元）")
    for name in gov.budgets:
        print(f"  {name:<10} 还能调用 {gov.affordable_calls(name, 0.1)} 次")

    print("\n[7] 调整预算：reviewer 从 0.5 提到 1.0 元")
    print(f"  调整结果={gov.adjust_budget('reviewer', 1.0)} "
          f"新上限={to_yuan(gov.budgets['reviewer'].limit_milli)}元")

    print("\n[8] 成本归因报告")
    print("\n".join("  " + l for l in gov.report().splitlines()))
    print("\n演示完成。")


def main() -> None:
    ap = argparse.ArgumentParser(description="多 Agent 预算治理与成本归因")
    ap.add_argument("--demo", action="store_true", help="运行内置演示")
    args = ap.parse_args()
    if args.demo or True:
        demo()


if __name__ == "__main__":
    main()
