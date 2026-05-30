---
name: trip-demand-router
description: >
  路由「行程定制」Agent 的用户需求到最小动作组合。用户并不总是要规划一整趟旅行——
  有时只想查个景点、找家餐厅、看眼天气。此技能先识别需求意图，再决定要不要跑完整
  41 步流程，还是只执行一两个动作。当用户请求涉及旅行、景点/酒店/餐厅/演出/交通/天气
  查询、行程规划、行程调整、费用估算、导出分享或预订时使用本技能。覆盖不到的需求，
  退化为「匹配语义最接近的单个动作」执行。
---

# 行程定制 · 需求路由技能

## 1. 为什么需要它

操作本体定义了 **41 个原子动作**（A1 需求采集 → A6 确认输出）。早期版本用一个
确定性的 `orchestrator.py` 按固定游标从第 1 步跑到第 41 步——但这只适合
「**规划一整趟旅行**」这一种需求，且每次都得跑全程。该编排器已移除，**改由本技能
直接驱动 LLM 对话**：先识别需求，再按需执行最小动作组合。

现实里用户的需求粒度差异极大：

- 「下周去成都，有什么好玩的？」→ 只需 **1 个查询动作**。
- 「帮我把行程里的火锅店换一家」→ 只需 **A5 替换 + A4 重校验**。
- 「帮我规划一次 5 天的云南亲子游」→ 才需要**完整流程**。

**本技能的职责**：把用户的自然语言需求 → 映射成一个**有序的动作子集（combo）**，
而不是无脑跑全流程。每个动作的语义、读写的数据本体类、所需参数，依然以
`data/unified_view.json`（operation.nodes/edges + flows）与 `agent/tools.json` 为准
——本技能只负责**选哪些动作、按什么顺序**，动作自身的契约不变。

## 2. 动作清单（41 个，按活动分组）

| 活动 | 动作 ID（标签） |
|---|---|
| **A1 需求采集**<br>(ask_user) | `collectDestination`(目的地) · `collectDateRange`(日期/天数) · `collectPartyProfile`(人数/同行) · `collectBudget`(预算) · `collectPreferences`(偏好标签) · `collectOrigin`(出发地) · `collectConstraints`(约束/忌讳) |
| **A2 资源检索** | `queryCandidateAttractions`(候选景点·DQ) · `queryCandidateHotels`(候选酒店·API) · `queryCandidateRestaurants`(候选餐厅·DQ) · `queryCandidatePerformances`(候选演出·API) · `queryIntercityTransport`(城际交通·API) · `queryWeather`(天气·API) · `queryOpeningHours`(开放时间·DQ) · `queryReservationRule`(预约规则·DQ) |
| **A3 行程编排** | `createItineraryDraft`(草稿) · `allocateNodesToDays`(按天分配) · `orderNodesByGeo`(地理动线排序) · `queryTransferTime`(两地耗时) · `insertTransferSegment`(插交通段) · `insertDiningNode`(插餐饮) · `assignAccommodation`(分配住宿) |
| **A4 校验与优化** | `calcOptimalRoute`(最优路线) · `checkTimeWindowConflict`(时间窗冲突) · `checkReservationFeasibility`(预约可行性) · `checkBudgetOverrun`(预算超支) · `generateFallback`(失败备选) · `rebalanceItinerary`(重新平衡) |
| **A5 交互调整** | `addNode`(增) · `removeNode`(删) · `replaceNode`(换) · `reorderNode`(调序) · `lockNode`(锁定) · `confirmItinerary`(确认) |
| **A6 确认与输出** | `estimateTotalCost`(估总价) · `generateItinerarySheet`(行程单) · `saveItinerary`(保存) · `saveAsTemplate`(存模板) · `shareItinerary`(分享) · `exportItinerary`(导出) · `convertToBooking`(转预订) |

> DQ = DataQuery（查资源相关数据库），API = 调外部 API，其余为计算/编辑类 Execution。

## 3. 决策流程（每次收到用户消息都走一遍）

1. **读状态**：回顾对话已有什么——是否已有行程草稿？已知哪些需求字段
   （目的地/日期/人数/预算/偏好/出发地/约束）？已检索到哪些候选资源？
2. **识别意图**：按下表（§4）把用户消息归类到一个 **Demand（D1–D15）**。
3. **取最小前置**（collect-just-enough，见 §5）：只补齐该 combo 真正需要、且
   当前还缺的参数；**绝不**为了查个天气把 A1 七步全问一遍。
4. **执行 combo**：按顺序逐个动作执行，遵循各动作在本体中的语义与读写契约。
5. **返回 + 续接**：给出该需求的直接结果，并主动提示可继续的下一步
   （例：查完景点后 →「要不要我据此排一份完整行程？」会切到 D1）。
6. **未命中** → 走 §6 兜底路由。

## 4. 常见需求 × 动作组合目录

| # | 需求意图 | 触发说法（示例） | 前置（缺则补采） | 动作组合（按序） |
|---|---|---|---|---|
| **D1** | 规划完整行程 | 「帮我规划/安排一次 N 天的 X 旅行」 | 全部 A1 | **完整流程**：A1 全部 → A2 全部 → A3 全部 → A4 全部 →（A5 按需）→ A6 输出。等价于跑默认游标全程。 |
| **D2** | 查景点 | 「X 有什么好玩的 / 推荐景点」 | 目的地（可选偏好） | `collectDestination?` → `queryCandidateAttractions` →（可选 `queryOpeningHours`、`queryReservationRule`） |
| **D3** | 找餐厅/美食 | 「X 有什么好吃的 / 推荐餐厅」 | 目的地 | `collectDestination?` → `queryCandidateRestaurants` |
| **D4** | 找酒店/住宿 | 「X 住哪 / 推荐酒店」 | 目的地、日期 | `collectDestination?` → `collectDateRange?` → `queryCandidateHotels` |
| **D5** | 查演出/活动 | 「X 有什么演出/演唱会/展」 | 目的地、日期 | `collectDestination?` → `collectDateRange?` → `queryCandidatePerformances` |
| **D6** | 查天气 | 「X 那几天天气怎么样」 | 目的地、日期 | `collectDestination?` → `collectDateRange?` → `queryWeather` |
| **D7** | 查交通 | 「从 A 到 B 怎么去 / 有什么车/机票」 | 出发地、目的地、日期 | 城际：`collectOrigin?` → `collectDestination?` → `collectDateRange?` → `queryIntercityTransport`；市内两点：`queryTransferTime` |
| **D8** | 查开放时间/预约 | 「X 几点开门 / 要不要预约 / 怎么约」 | 景点名（或已有候选） | `queryOpeningHours` 和/或 `queryReservationRule` |
| **D9** | 估算费用 | 「这趟大概多少钱 / 预算够吗」 | 已有行程或候选集 | `estimateTotalCost` →（已知预算则 `checkBudgetOverrun`） |
| **D10** | 调整已有行程 | 「把 X 换成 Y / 加个 X / 删掉 X / 换个顺序 / 锁定 X」 | 已有行程草稿 | 选对应 A5：`addNode`/`removeNode`/`replaceNode`/`reorderNode`/`lockNode` → 回环校验 `checkTimeWindowConflict` + `calcOptimalRoute` →（有冲突则 `rebalanceItinerary`）。**这就是 A5→A4 修订回环** |
| **D11** | 校验/优化行程 | 「看看行程合不合理 / 优化下路线」 | 已有行程草稿 | `calcOptimalRoute` → `checkTimeWindowConflict` → `checkReservationFeasibility` → `checkBudgetOverrun` →（有问题则 `rebalanceItinerary` / `generateFallback`） |
| **D12** | 仅编排已选资源 | 「我景点都选好了，帮我排个行程」 | 候选资源 + 日期 | A3 全部：`createItineraryDraft` → `allocateNodesToDays` → `orderNodesByGeo` → `queryTransferTime` → `insertTransferSegment` → `insertDiningNode` → `assignAccommodation` → 接 D11 校验 |
| **D13** | 导出/分享/保存 | 「导出 / 发我 / 保存 / 生成行程单 / 存为模板」 | 已确认行程 | `generateItinerarySheet` →（`exportItinerary` \| `shareItinerary` \| `saveItinerary` \| `saveAsTemplate`，按用户措辞择一或多） |
| **D14** | 一键预订 | 「帮我订 / 下单」 | 已确认行程 | `confirmItinerary`(若未确认) → `estimateTotalCost` → `convertToBooking` |
| **D15** | 确认行程 | 「就这么定了 / 确认」 | 已有行程草稿 | `confirmItinerary` |

### 组合原则
- **从右往左补前置**：combo 第一个数据动作需要哪些参数，就只补哪些 A1 采集动作；
  其余 A1 动作跳过。
- **A2 查询类可独立执行**：D2–D8 这些查询动作不依赖行程草稿，拿到目的地/日期即可单跑。
- **A5 永远带 A4 回环**：任何对已有行程的编辑（D10）执行后必须重新校验，避免改出冲突。
- **A6 需要「已确认/已生成」前提**：D13/D14 前若行程未成形，先提示用户走 D1 或 D12。

## 5. 取最小前置（collect-just-enough）

每个数据/编排动作都有它必需的输入参数。补前置时：

1. 先回顾对话上下文，看哪些参数已经有了。
2. 只对「**combo 需要 + 当前缺失**」的参数，用对应的 A1 采集动作向用户提问。
3. 能从本轮用户消息里直接解析出来的（如「下周去成都」已含目的地+模糊日期），
   直接采纳，**不要再多问**。

**参数 → 采集动作 速查**：目的地→`collectDestination`；日期/天数→`collectDateRange`；
人数/同行→`collectPartyProfile`；预算→`collectBudget`；偏好→`collectPreferences`；
出发地→`collectOrigin`；约束/忌讳→`collectConstraints`。

> 例：D6 查天气只需 `collectDestination` + `collectDateRange`。若用户已说「去成都玩三天」，
> 两者都能解析出来 → 0 次额外提问，直接 `queryWeather`。

## 6. 兜底路由（需求未命中 D1–D15）

1. 从用户消息中抽出**意图内核** = 主要动词 + 宾语（如「比较→酒店」「附近→咖啡」）。
2. 把内核与 §2 的 **41 个动作标签**做语义匹配，取相似度最高者。
3. 检查该动作的前置参数（§5），collect-just-enough 后**单步执行**它，返回结果。
4. 若意图明显是多步但不在目录里，**拆解为最接近的若干 D**，依次执行。
5. 若与旅行完全无关（如「写首诗」），如实说明本 Agent 范围仅限行程定制，不强行套用动作。

**兜底示例**：
- 「帮我看看故宫和颐和园哪个值得去」→ 无完全匹配 → 最近动作 `queryCandidateAttractions`
  （带这两个景点作过滤）+ 可选 `queryOpeningHours` 辅助判断。
- 「我想找个能带宠物的酒店」→ 最近动作 `queryCandidateHotels`，把「宠物友好」作为偏好约束。

## 7. 架构定位（编排器已移除）

原先的 `orchestrator.py` 已删除——它只会按固定 41 步游标跑全程，无法按需裁剪。
现在的运行方式是：**前端 `trip_planner_agent.html` 的聊天直接调用 LLM
（经 `trip_planner_server.py` 的 `/v1/chat/completions` 代理），本技能的路由逻辑
已写入该页面的 `SYSTEM_PROMPT`**，由 LLM 据此决定动作组合。

- 本技能是**目标选择层（goal selector）**：决定调用哪些本体动作、顺序如何，
  并据 §3 流程驱动整段对话。
- `data/unified_view.json` 与 `agent/tools.json` 是**本体规格层**：定义每个动作的语义、
  读写的数据本体类、所需参数。本技能在其约束内选择与排序，不改变动作自身契约。
- 当意图为 **D1（完整规划）** 时，等价于按 41 步顺序完整走一遍。
- 当意图为子集时，按 combo 顺序**逐个**完成相应动作即可。
- 若后续要恢复确定性的服务端执行（真实写库 / 调真实 API），可重新引入一个
  「按指定动作列表执行」的子集编排器，让本技能产出动作列表、由它落地。
