---
name: localvision-hardcode-removal
overview: 按你确认的方向（拆分原 `host_runtime_proxy`、允许破坏性调整）执行一次性全量重构：彻底移除硬编码/兜底链路，改为 Planner 纯模型决策 + 严格契约执行，并建立真实可阻断的治理与验收闭环；同时执行“最小代码/最少文件”策略与权威开源架构对齐（LangChain/LangGraph、vLLM、MCP 官方实现优先）。
todos:
  - id: p0-baseline-error-first
    content: 先复现并修复当前 JSON/命令报错，建立重构前问题基线与失败样例。
    status: completed
  - id: p1-remove-planner-selector-fallbacks
    content: 移除 Planner/Selector/ExecutionLoop 的所有硬编码选择与兜底执行链。
    status: completed
  - id: p2-split-host-runtime-tools
    content: 拆分 host_runtime_proxy 为原生 MCP 工具并更新网关注册与调用契约。
    status: completed
  - id: p3-vlm-single-path
    content: 将 VLM 收敛为 UI-TARS 单一路径（严格 bbox 输出），去除本地规则推断。
    status: completed
  - id: p4-web-real-implementation
    content: 重建 Web 工具为真实浏览器/抓取/下载实现，移除模拟状态与占位逻辑。
    status: completed
  - id: p5-office-ide-hardening
    content: 强化 Office/IDE 工具能力并从主链移除旧 office 伪简化路径。
    status: completed
  - id: p6-governance-gates-real
    content: 升级治理扫描与回归测试为真实仓库阻断门禁。
    status: completed
  - id: p7-acceptance-20tasks-loop
    content: 重写验收与任务包执行验证，完成 20 条任务逐条闭环到 100%。
    status: in_progress
  - id: p8-research-traceability
    content: 建立“研究-实现-测试”追踪文档，固化决策来源与迁移依据。
    status: completed
  - id: p9-minimal-prune-pass
    content: 按模块边界执行文件与代码极简化清理，删除所有重复/伪实现/历史兜底残留。
    status: completed
  - id: p10-authoritative-architecture-alignment
    content: 将核心链路与 LangChain/LangGraph、vLLM、MCP 官方规范对齐，并在文档中逐项建立来源映射。
    status: completed
isProject: false
---

# LocalVision 全量去硬编码重构计划

## 目标与硬约束

- 仅保留一条执行架构：`Planner(gemma3:latest)` 决策 -> `MCP/VLM` 执行 -> 结构化反馈 -> 失败即显式失败/重规划；禁止任何正则/关键词兜底替代模型决策。
- 采用你选择的方案：拆分 `host_runtime_proxy`（不再使用代理式语义翻译），并允许破坏性接口重构。
- VLM 仅用于视觉任务（bbox grounding + 键鼠执行）；非视觉任务优先走确定性 MCP 工具。
- 验收标准升级为“真实任务达成”，不接受仅文件存在/状态码通过这类浅层通过。
- 执行“最小代码/最少文件”原则：同一职责仅保留一套实现，重复模块必须合并或删除。
- 模块化约束不放松：删除冗余后仍保持清晰边界（planner/orchestrator/tool/runtime/verifier），禁止“少文件但大杂烩”。
- 优先采用权威开源架构和官方文档，不自造协议、不自造编排语义、不自造模型调用格式。

## 现状问题基线（将被清除）

- 规划与工具选择层存在显式硬编码：`[src/agent/mcp_plane/selector/dynamic_tool_selector.py](src/agent/mcp_plane/selector/dynamic_tool_selector.py)`、`[src/agent/model_plane/planner/planner_service.py](src/agent/model_plane/planner/planner_service.py)`。
- 执行层存在多级 fallback 与跨工具兜底：`[src/agent/control_plane/orchestration/execution_loop.py](src/agent/control_plane/orchestration/execution_loop.py)`。
- Host 代理层大量正则+启发式翻译：`[src/agent/mcp_plane/tools/host_runtime_proxy_tool.py](src/agent/mcp_plane/tools/host_runtime_proxy_tool.py)`。
- VLM 路径存在本地规则策略兜底：`[src/agent/host_runtime/vlm/ui_tars_host_runner.py](src/agent/host_runtime/vlm/ui_tars_host_runner.py)`。
- Web/Companion/Acceptance 含明显假实现或浅验证：`[src/agent/mcp_plane/tools/web/](src/agent/mcp_plane/tools/web/)`、`[tests/acceptance/](tests/acceptance/)`。

## 目标架构（单路径、无兜底）

```mermaid
flowchart TD
  userTask[UserTask] --> planner[Planner_gemma3]
  planner --> actionPlan[ActionPlan_JSONSchema]
  actionPlan --> dispatcher[ExecutionDispatcher]
  dispatcher --> mcpTools[MCPTools_StrictSchemas]
  dispatcher --> vlmExec[VLM_UI_TARS_BBox]
  mcpTools --> feedback[ExecutorFeedback]
  vlmExec --> feedback
  feedback --> verifier[Verifier_Assertions]
  verifier --> report[RunReport_Artifacts]
```

## 极简化与模块化双约束（新增）

- 一能力一实现：每种能力只允许一个主实现入口（例如浏览器会话、内容抽取、VLM 推理）。
- 一层一职责：控制层不带业务语义、工具层不带规划语义、运行时不带任务语义。
- 删减优先级：
  - 第一优先：删除硬编码/fallback/正则任务适配代码。
  - 第二优先：删除重复工具与模拟工具（同功能多个版本只保留一个）。
  - 第三优先：删除“仅为通过测试而存在”的占位逻辑与测试。
- 删除前置规则：凡是无法提供真实业务价值、或仅作为“兜底容错”的代码/文件，均纳入删除清单。

## 权威架构对齐基线（新增）

- 编排范式：优先对齐 `LangGraph/LangChain` 的 state graph + tool calling 设计，不再扩展自定义分叉编排语义。
- 推理服务：优先对齐 `vLLM` 的 OpenAI-compatible serving 规范；本地模型服务必须使用有官方文档的标准接口。
- 工具协议：严格对齐 `Model Context Protocol (MCP)` 官方 schema、discovery、invoke 语义。
- 浏览器执行：优先采用 `Playwright` 官方能力与成熟并发模式；禁止内存状态模拟浏览器行为。
- 可追溯要求：每个核心改造点必须在 `[here/specs/1-localvision-next/research.md](here/specs/1-localvision-next/research.md)` 记录“来源文档 -> 设计决策 -> 代码落点”。

## 工作流与改造清单

### 1) 先做错误优先修复与基线冻结

- 复现并修正最近的命令序列化问题（`Unterminated string in JSON`），并补充最小复现测试，避免后续回归。
- 输出“当前违规点清单”（硬编码、fallback、mock 测试）作为重构前基线。
- 相关文件：`[scripts/testing/run_frontend_nl_tasks.py](scripts/testing/run_frontend_nl_tasks.py)`、`[scripts/testing/run_taskpack_one_by_one.py](scripts/testing/run_taskpack_one_by_one.py)`、`[var/reports/](var/reports/)`。

### 1.1) 文件与代码极简化清单冻结（新增）

- 建立“保留/合并/删除”清单，逐文件标记去留理由，目标是“更少文件 + 更少代码 + 更清晰边界”。
- 优先删除候选（以最终替换完成为前提）：
  - `[src/agent/mcp_plane/tools/host_runtime_proxy_tool.py](src/agent/mcp_plane/tools/host_runtime_proxy_tool.py)`（代理式 NLP 翻译工具）。
  - `[src/agent/mcp_plane/selector/dynamic_tool_selector.py](src/agent/mcp_plane/selector/dynamic_tool_selector.py)`（语义筛选层）。
  - `[src/agent/mcp_plane/tools/web/web_03_tab_window_tool.py](src/agent/mcp_plane/tools/web/web_03_tab_window_tool.py)`（内存态 tab 模拟）。
  - `[src/agent/mcp_plane/tools/web/web_12_media_tool.py](src/agent/mcp_plane/tools/web/web_12_media_tool.py)`（内存态媒体模拟）。
  - `[src/agent/control_plane/orchestration/companion_demo_workflow.py](src/agent/control_plane/orchestration/companion_demo_workflow.py)`（伪 demo 工作流）。
  - `[src/agent/control_plane/orchestration/companion_media_workflow.py](src/agent/control_plane/orchestration/companion_media_workflow.py)`（伪媒体工作流）。
- 对保留模块要求：如果同类能力存在多个入口，必须收敛为一个入口并删除其它入口文件。

### 1.2) 权威架构映射冻结（新增）

- 先冻结“参考实现映射表”（写入研究文档）：
  - `LangChain/LangGraph` -> Planner/Execution state machine 与 tool invocation 契约。
  - `vLLM` -> 模型服务接口规范、结构化输出模式与并发推理策略。
  - `MCP 官方文档/SDK` -> 工具注册、discover、invoke、错误模型。
  - `Playwright 官方文档` -> 浏览器导航、上下文、截图、下载、事件同步。
- 任何新增流程必须先找到对应官方文档或成熟开源实现；找不到就不实现该“自造逻辑”。

### 2) 删除 DynamicToolSelector 的语义特判，改为全工具目录输入

- 将 `DynamicToolSelector` 重构为“无业务判断的 catalog provider”（或直接移除选择器）。
- Planner 统一接收完整工具 schema，不再由代码筛选“可能工具”。
- 相关文件：`[src/agent/mcp_plane/selector/dynamic_tool_selector.py](src/agent/mcp_plane/selector/dynamic_tool_selector.py)`、`[src/agent/control_plane/orchestration/execution_loop.py](src/agent/control_plane/orchestration/execution_loop.py)`。

### 3) 拆分 `host_runtime_proxy` 为原生 MCP 工具（核心）

- 新增独立 MCP 工具：`desktop_tool`、`filesystem_tool`、`ide_tool`、`system_tool`、`screenshot_tool`、`keyboard_mouse_tool`、`vlm_tool`（命名可按现有约定落地）。
- 每个工具只做契约校验 + 透传调用，不做自然语言解析、不做语义猜测、不做路径/内容推断。
- 彻底下线 `HostRuntimeProxyTool` 的 `_heuristic_host_command`、正则抽取链与 action alias 语义翻译，并删除整个工具文件。
- 相关文件：`[src/agent/mcp_plane/tools/host_runtime_proxy_tool.py](src/agent/mcp_plane/tools/host_runtime_proxy_tool.py)`（删除或废弃）、`[src/agent/mcp_plane/tools/tool_runtime_registry.py](src/agent/mcp_plane/tools/tool_runtime_registry.py)`、`[src/agent/mcp_plane/tools/invocation_adapter.py](src/agent/mcp_plane/tools/invocation_adapter.py)`、`[src/agent/mcp_plane/gateway/mcp_gateway_router.py](src/agent/mcp_plane/gateway/mcp_gateway_router.py)`。

### 4) Planner 严格化：仅模型产出计划，不允许本地补全计划

- 移除本地 heuristic 规划路径：`_plan_with_local_heuristic`、`_default_payload_for_tool`、`_prefer_host_runtime_mcp`、`_augment_with_objective_clauses` 等策略补丁。
- 保留 JSON 修复仅作为“格式修复器”（不改变语义与工具选择）；修复失败则显式失败并返回可诊断错误。
- Planner Prompt 仅描述工具 schema、约束与输出契约，不给“关键词到工具”的规则引导。
- 相关文件：`[src/agent/model_plane/planner/planner_service.py](src/agent/model_plane/planner/planner_service.py)`、`[src/agent/model_plane/planner/planner_output_parser.py](src/agent/model_plane/planner/planner_output_parser.py)`、`[configs/model_registry/models.yaml](configs/model_registry/models.yaml)`。

### 5) ExecutionLoop 去兜底与取消能力硬化

- 移除 `_ensure_mandatory_steps` 注入、`MCP_AUTO_FALLBACK`、`_build_cross_tool_fallback`、MCP 本地实例 fallback。
- 执行器仅按计划执行；任何失败都结构化回传给 Planner（replan 或 fail），不跨工具“帮你猜”。
- 取消机制升级：run 级 cancellation token 下沉到每个 action，长调用可中断；避免前台取消后后台继续跑。
- 相关文件：`[src/agent/control_plane/orchestration/execution_loop.py](src/agent/control_plane/orchestration/execution_loop.py)`、`[src/agent/control_plane/api/routes/monitor.py](src/agent/control_plane/api/routes/monitor.py)`、`[src/agent/mcp_plane/gateway/host_runtime_client.py](src/agent/mcp_plane/gateway/host_runtime_client.py)`。

### 6) VLM 改为严格 UI-TARS 视觉执行链

- 删除 `_infer_local_policy` 中的关键词动作规则和 `_extract_quoted_text` 类规则分支；改为单一 UI-TARS 推理路径。
- 若模型不可用/输出不合法，直接失败并上抛，不做本地规则兜底。
- 输出必须含 action + payload；点击类强制 bbox/坐标校验，键鼠动作仅执行模型给出的 payload。
- 相关文件：`[src/agent/host_runtime/vlm/ui_tars_host_runner.py](src/agent/host_runtime/vlm/ui_tars_host_runner.py)`、`[src/agent/host_runtime/service/command_api.py](src/agent/host_runtime/service/command_api.py)`。

### 7) Web 能力重建（真实可执行，替换假实现）

- 重写 `web_02/03/04/05/06/07/12/13`：从“字符串/内存状态模拟”升级为真实浏览器会话（优先 Playwright MCP）。
- 建立并发抓取与抽取链：查询->候选页->并发获取->正文抽取->证据回写，支持页面深入导航而非停留搜索页。
- 统一下载/资产抽取为真实网络 I/O 与真实文件落盘，返回可验证证据（hash/path/content length）。
- 若有能力与 Playwright MCP 重叠，优先合并为更少的工具文件，减少重复包装层。
- 相关文件：`[src/agent/mcp_plane/tools/web/web_02_discovery_navigation_tool.py](src/agent/mcp_plane/tools/web/web_02_discovery_navigation_tool.py)`、`[src/agent/mcp_plane/tools/web/web_03_tab_window_tool.py](src/agent/mcp_plane/tools/web/web_03_tab_window_tool.py)`、`[src/agent/mcp_plane/tools/web/web_12_media_tool.py](src/agent/mcp_plane/tools/web/web_12_media_tool.py)`、`[src/agent/mcp_plane/tools/web/web_13_asset_page_tool.py](src/agent/mcp_plane/tools/web/web_13_asset_page_tool.py)`、`[src/agent/mcp_plane/tools/browser/playwright_mcp_connector.py](src/agent/mcp_plane/tools/browser/playwright_mcp_connector.py)`、`[src/agent/mcp_plane/tools/content/content_extraction_pipeline.py](src/agent/mcp_plane/tools/content/content_extraction_pipeline.py)`。

### 8) Office 与 IDE 路径收敛

- Office 任务默认走 `office_word/excel/powerpoint`，强化操作 schema（字体、字号、段落、表格、分页、幻灯片结构等）。
- 清理旧 `OfficeOperator` 的“最小生成”路径在规划主链上的入口，仅保留必要宿主能力。
- IDE 任务走独立 IDE 工具并增加执行结果回读（stdout/stderr/returncode/path existence）证据。
- 相关文件：`[src/agent/mcp_plane/tools/office/office_word_tool.py](src/agent/mcp_plane/tools/office/office_word_tool.py)`、`[src/agent/mcp_plane/tools/office/office_excel_tool.py](src/agent/mcp_plane/tools/office/office_excel_tool.py)`、`[src/agent/mcp_plane/tools/office/office_powerpoint_tool.py](src/agent/mcp_plane/tools/office/office_powerpoint_tool.py)`、`[src/agent/host_runtime/device/office_operator.py](src/agent/host_runtime/device/office_operator.py)`、`[src/agent/host_runtime/device/ide_operator.py](src/agent/host_runtime/device/ide_operator.py)`。

### 9) 治理与门禁从“示例检测”升级为“真实阻断”

- 重构扫描器：从示例字符串测试改为扫描真实仓库代码并分级（error/warn/info）。
- 将 governance API 与 quality 脚本统一使用同一规则引擎，指标来自真实扫描结果，不再是占位计数。
- 回归测试改写为“违规必须为 0 才通过”，并覆盖“不得存在 fallback/heuristic/mocked-e2e”规则。
- 增加“文件删减门禁”：新增代码不得引入重复实现；同类能力新增文件需要给出“无法复用既有模块”的证据。
- 相关文件：`[scripts/quality/scan_hardcoding.py](scripts/quality/scan_hardcoding.py)`、`[scripts/quality/scan_semantic_specialization.py](scripts/quality/scan_semantic_specialization.py)`、`[scripts/quality/run_quality_gates.py](scripts/quality/run_quality_gates.py)`、`[src/agent/control_plane/api/routes/governance.py](src/agent/control_plane/api/routes/governance.py)`、`[tests/regression/governance/test_no_hardcoding_rules.py](tests/regression/governance/test_no_hardcoding_rules.py)`、`[tests/regression/governance/test_no_semantic_specialization.py](tests/regression/governance/test_no_semantic_specialization.py)`、`[tests/regression/governance/test_policy_violations_zero.py](tests/regression/governance/test_policy_violations_zero.py)`。

### 10) 验收体系升级：真实任务验证 + 20 条逐条闭环

- 重写 acceptance/companion 测试，移除“仅检查文件存在或固定返回值”的伪验证。
- 增加任务级断言器：路径正确性、内容完整性、应用焦点正确性、取消后无后台动作、网页进入目标页证据、下载文件 hash/大小、Office 内容结构正确。
- 用 `nl_examples_20.txt` 逐条执行：每条任务必须满足 100% 断言才算通过，否则阻断并修复再跑。
- 相关文件：`[tests/acceptance/](tests/acceptance/)`、`[scripts/testing/run_frontend_nl_tasks.py](scripts/testing/run_frontend_nl_tasks.py)`、`[scripts/testing/run_taskpack_one_by_one.py](scripts/testing/run_taskpack_one_by_one.py)`、`[scripts/testing/taskpacks/nl_examples_20.txt](scripts/testing/taskpacks/nl_examples_20.txt)`。

### 11) 研究与设计追踪（满足“百篇资料”与可审计）

- 将现有研究资产与新增资料汇总为“设计决策追踪文档”：每项架构决策绑定来源（论文/官方文档/开源实现）与迁移理由。
- 输出“研究->实现->测试”三向可追踪关系，避免再出现“设计正确、实现空转”。
- 每项关键实现（Planner 编排、VLM 执行、Web 浏览、治理门禁）必须至少绑定 2 个权威来源（官方文档或高质量开源仓库）。
- 相关文件：`[here/reference.md](here/reference.md)`、`[here/specs/1-localvision-next/research.md](here/specs/1-localvision-next/research.md)`、`[here/specs/1-localvision-next/tasks.md](here/specs/1-localvision-next/tasks.md)`、`[here/specs/1-localvision-next/plan.md](here/specs/1-localvision-next/plan.md)`。

### 12) 权威框架优先实现策略（新增）

- Planner/Orchestration：优先采用 `LangGraph` 风格状态图，不再维护自定义“隐式步骤注入”逻辑。
- Tool Calling：优先采用 `LangChain` 结构化输出/工具调用模式，减少自研解析代码量。
- LLM Serving：优先采用 `vLLM` 的标准服务接口与并发推理能力；若使用其它服务，必须有同等级官方规范并记录理由。
- 协议层：全面对齐 `MCP` 官方 schema，工具输入输出严格 schema 校验，不允许自由文本猜测。
- Web 自动化：以 `Playwright` 官方 API 为主，避免维护自造浏览器状态机。

## 完成判定（DoD）

- 代码层：不存在业务语义硬编码路由、正则任务适配、跨工具 fallback 兜底。
- 极简层：重复实现清零；同职责只保留一个实现入口；总文件数与总代码量相对重构前显著下降。
- 运行层：取消任务后不再出现后台持续执行与弹窗污染；输入焦点仅落在目标应用。
- 能力层：Web 深入导航/抽取/下载、Office 程序化编辑保存、IDE 打开与执行、VLM bbox 控制均可稳定复现。
- 测试层：治理扫描与 acceptance 为真实阻断门禁；`nl_examples_20` 全量逐条 100% 通过并可复验。
- 设计层：所有核心模块均可在研究文档中追溯到权威来源（LangChain/LangGraph、vLLM、MCP、Playwright 等），不存在“无法解释来源”的自造关键逻辑。

