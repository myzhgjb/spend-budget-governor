# spend-budget-governor（多 Agent 预算治理器）

## 1. 项目介绍

给多个 Agent 自主调用 LLM/工具的权限，成本很容易失控。本项目实现预算治理器：为每个 Agent 分配预算，记录每笔成本事件，调用前用 `would_exceed` 做预防性熔断（超额直接拒绝，不花完再拦），并提供按 Agent/模型/类型的成本归因报告。金额用"毫"（1 元=1000 毫）整数存储，杜绝浮点误差累积。灵感来自 Hacker News 的 [Show HN: Cubebot – self-hosted AI agents with their own memory and computer](https://news.ycombinator.com/item?id=50704614)（github.com/vicotrbb）——per-agent 的 spend 追踪与授权控制。纯标准库重写。

## 2. 核心架构

- **AgentBudget**：单 Agent 账户（上限/已花/告警比例/激活态），`status()` 返回 ok/near_limit/blocked。
- **SpendGovernor**：预算分配、预防性熔断 `charge()`、暂停/恢复、调整预算、告警、事件过滤、可支撑调用次数估算。
- **CostEvent**：成本事件（agent/model/kind/金额/时间），支撑 `by_agent`/`by_model`/`by_kind`/`top_spenders` 归因。
- **report()**：输出预算使用率表格 + 多维归因的成本报告。
- **设计取舍**：熔断在调用前发生，成本不失控；整数计账避免 `0.1+0.2≠0.3` 的浮点问题。

## 3. 目录结构

```
spend-budget-governor/
├── src/spend_governor.py            # 核心实现（308 行，零第三方依赖）
├── tests/test_spend_governor.py     # 20 项 unittest
├── tests/make_screenshots.py        # 截图脚本
├── screenshots/                     # 01-tests.png / 02-demo.png
├── README.md
└── .gitignore
```

## 4. 运行过程（真实实测输出）

```bash
python -m unittest discover -s tests -v   # Ran 20 tests ... OK
python src/spend_governor.py --demo
```

实测输出节选：

```
[1] 正常计费
  researcher  0.30元 -> True [ok] 计费成功
  researcher  0.40元 -> True [near_limit] 计费成功
  coder       0.50元 -> True [ok] 计费成功
[2] 预防性熔断：researcher 只剩 0.30 元，尝试花 0.50 元
  False [blocked] 预算熔断：researcher 剩余 0.3 元，本次需 0.5 元
[3] 未分配预算的 Agent
  False [blocked] Agent 'stranger' 未分配预算
[5] 预算告警
  researcher 使用率 70%，接近预算上限
[6] 剩余额度可支撑调用次数（按每次 0.1 元）
  researcher 还能调用 3 次 / coder 还能调用 13 次
[8] 成本归因报告（节选）
  总支出：1.5 元 / 事件数：5
  按模型：gpt-4o=0.7元  deepseek-v4-pro=0.5元  ...
  按类型：llm=1.3元  tool=0.2元
```

## 5. 截图说明

- `screenshots/01-tests.png`：20 项测试全部通过。
- `screenshots/02-demo.png`：计费、熔断、告警、成本归因报告的完整输出，微软雅黑渲染中文。

## 6. 与参考项目的差距 + 许可

[Cubebot](https://news.ycombinator.com/item?id=50704614) 在生产级 Rust 系统里做 per-agent 授权、加密密钥库、审计日志与多模型路由。本项目是进程内最小实现：金额由调用方手工上报（不接真实 LLM 计费 API），无持久化与并发控制。定位为"预算治理与成本归因机制"的可运行教学样本。

**许可**：MIT License。
