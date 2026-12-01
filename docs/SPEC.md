# 商场装修夜间施工权限问答的请求和发布契约

## ask-permit 请求字段

| 字段 | 类型 | 样例 |
|---|---|---|
| `mall` | 业务范围编码 | `loquat-plaza` |
| `subject` | 稳定业务主体编码 | `preview-operator` |
| `text` | 查询原文，最多 1000 字符 | `装修` |
| `at` | 含时区偏移的时间，仅值班回放使用 | `2030-06-05T14:00:00Z` |
| `request_id` | 当期幂等键，可选 | `desk-preview` |
| `limit` | 1 到 30 条 | `3` |

`facts` 接受下表字段，数字必须有限，时间统一转为 UTC。`!` 或 `-` 可在单独的检索词前表示排除。普通查询的业务时点由服务器确定。

| 业务字段 | 类型 | 示例 |
|---|---|---|
| `wing` | `text` | `"east"` |
| `work_type` | `text` | `"low-noise"` |
| `proposed_at` | `time` | `"2030-06-05T14:20:00Z"` |
| `noise_dba` | `number` | `58` |

## 多工序装修单

`operations` 是可选顶层字段。给出时，请求从单条条款问答转为给整张装修单排开工时段，不再按 `limit` 截断候选。

| 字段 | 类型 | 说明 |
|---|---|---|
| `margin_minutes` | `number` | 整单默认改班余量，可被工序级字段覆盖，默认 0 |
| `operations` | 数组，1 到 32 项 | 每项是一道工序 |

工序字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | `text` | 工序标识，整单内唯一；省略时按序号生成，保留值 `whole-order` 不可用 |
| `wing` / `work_type` / `noise_dba` | 同 `facts` | 省略时继承请求级 `facts` |
| `declared_from` / `declared_until` | `time` | 申报时段，含起始不含结束 |
| `duration_minutes` | `number` | 所需时长，须落在申报时段内 |
| `margin_minutes` | `number` | 该工序开工前的改班余量，默认取整单值 |
| `hoarding` | `text` | 占用围挡；省略表示共用围挡，共用围挡的工序归为一组 |

规则：

- 每道工序的排程时段（开工 + 所需时长）必须整段落在一条当期有效、且主体有权读取的条款的 `work_starts` 至 `work_ends`、`valid_from` 至 `valid_until` 之内。仅覆盖开工时点、处于运行禁用、或属于其他授权组的条款都不能引用。
- 同一围挡的工序不得重叠，且后一道工序在前一道结束之后还需让出两者申报的较大改班余量。不同围挡之间互不影响。
- 排程优先让整单尽早开工；若最早开工会让后续工序失去余量，则改换工序次序或推迟，直到找到可行排程。找不到可行排程时整单不引用任何条款。
- 结果按整单签收：`order.acceptance_choice` 为 `whole-order`，`permit_citations` 每道工序一条（`id` 为工序标识，`clause` 为被引条款）。整单不可行时返回 `send-to-night-supervisor`，`order.blocked` 逐工序给出原因。

## 状态与生效

`publication` 唯一标记一张变更单，`expected_cursor` 是发单时查询到的记录游标。`changes` 包含 `put` 和 `delete` 操作。`clause` 是主记录类型，属性明细可查看 `sample_data/clause-opening.json`。`alias` 指向主记录，`signal` 保存上游观测，`block` 保存独立运行禁用。一个变更单内同一记录只接受一次。非法普通录入按行隔离，破损停用命令使整张变更单回滚。

发布和代际切换串行提交。`generation` 表示被读到的目录，`cursor` 表示最近成功的目录写操作。切换旧代际时当前停用登记仍然生效。`valid_from` 包含起始时点，`valid_until` 到达即失效。读取方先锁定一个发布视图，再沿检索、资质判断、结果编排及回执写入传递版本。

## 结果

正常动作 `cite-night-work-permission` 会返回 `permit_citations` 及入选来源。无法自动裁决时返回 `send-to-night-supervisor`，`reasons` 按业务拒绝原因汇总。回执绑定主体、即时授权组和发布游标，重试相同幂等键可凭回执复现当期决策。`as_of` 为决策时点，`decision_window` 列明复核截止时点。授权变化、运行禁用生效或回执到期后，重新查询需要使用新的幂等键。

值班签收可调用 `POST /clause/receipts/{identity}/record-permit-check?scope=loquat-plaza`，请求体为 `{"choice":"候选标识"}`。调用者须具备当期回执的主体和授权组。服务保存首次签收时间、回执版本及业务证据。

整单回执同样使用该入口，`choice` 固定为 `whole-order`。签收时逐道工序核对其 `proof_expires`：全部未过期才返回 `record-permit-check` 并保存排程；只要有一道工序的依据已过期，整单拒绝签收，返回 `send-to-night-supervisor`、`reason` 为 `whole_order_proof_expired`，`expired_operations` 列出过期工序，并转值班复核。该拒绝同样按首次签收时间保存，`activity` 的 `recent_order_checks` 可查。
