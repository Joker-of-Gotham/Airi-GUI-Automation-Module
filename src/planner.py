"""Task Planner — normalize instruction + generate three-level execution plan.

Uses Ollama qwen3:8b with JSON schema constraints.
Plan structure: Phase → Step → Action

Includes a multi-round validation layer that:
  1. Extracts tools / template refs from the generated plan
  2. Compares against dynamically derived known-tool set
  3. Auto-fixes simple issues (fuzzy tool match, URL/text confusion)
  4. Uses short-context LLM dialogue to fix remaining issues
  5. Iterates until all issues are resolved
"""
from __future__ import annotations

import json
import logging
import re
from difflib import get_close_matches
from typing import Any

from src.llm import extract_json

logger = logging.getLogger("localvision.planner")

# ── Tool definitions with argument signatures (provided to planner) ──

SKILL_LIST = """\
## 文件系统
fs.write_file(path, content)        — 写文件(自动创建父目录); args: {{"path":"绝对路径","content":"内容"}}
fs.read_file(path)                  — 读文件; args: {{"path":"绝对路径"}}
fs.ensure_dir(path)                 — 创建目录; args: {{"path":"绝对路径"}}
fs.list_dir(path)                   — 列出目录内容; args: {{"path":"绝对路径"}}
fs.file_exists(path)                — 检查文件/目录是否存在; args: {{"path":"绝对路径"}}
fs.move_file(src, dst)              — 移动/重命名文件; args: {{"src":"源绝对路径","dst":"目标绝对路径"}}
fs.copy_file(src, dst)              — 复制文件; args: {{"src":"源绝对路径","dst":"目标绝对路径"}}

## 系统与进程
shell.run_command(command, timeout, working_directory)
  — 执行PowerShell命令; args: {{"command":"命令","timeout":60,"working_directory":"工作目录(可选)"}}
  — timeout默认60秒, 可按需调大; working_directory设置命令执行时的工作目录
shell.get_env(name)                 — 读取环境变量; args: {{"name":"变量名如USERPROFILE"}}
os.open_with_default(path)          — 用默认程序打开(文件不存在会自动创建); args: {{"path":"绝对路径"}}
os.start_process(executable, args)  — 启动进程; args: {{"executable":"简短命令名如code/notepad","args":["参数"]}}
  — executable用简短名（如"code"），系统自动解析PATH
  — 支持URI协议: "ms-settings:about", "mailto:x@y.com" 等

## 浏览器
browser.open_url(url)               — 在浏览器打开URL; args: {{"url":"完整URL"}}

## 互联网信息获取
web.research(goal, context, save_dir)
  — 【首选】多步互联网研究：内部由LLM自主驱动搜索→抓取→提取→下载的完整链路
  — args: {{"goal":"要收集的信息（自然语言描述）","context":"补充上下文（可选）","save_dir":"文件保存目录（可选）"}}
  — 适用：不知道URL、需要多次搜索/跳转、信息分散在多个页面、需要下载文件/图片
  — ⚠ 输出是**文本**（研究结果+发现的URL），**不是URL**！不能直接用作browser.open_url的url参数
  — {{{{prev}}}}得到结构化的研究结果文本，适合写入文件
web.search(query, num_results)
  — 搜索互联网返回URL列表; args: {{"query":"搜索关键词","num_results":5}}
  — {{{{prev}}}}得到第一条搜索结果的URL，可直接用于browser.open_url
web.fetch_content(url)
  — 已知确切URL时直接抓取正文; args: {{"url":"完整URL"}}
  — {{{{prev}}}}得到干净正文
web.find_in_page(url, keyword)
  — 在网页中搜索关键词; args: {{"url":"完整URL","keyword":"关键词"}}
web.screenshot(url, save_path)
  — 网页截图; args: {{"url":"完整URL","save_path":"绝对路径.png"}}
web.download_file(url, save_path)
  — 下载文件到本地; args: {{"url":"直链URL","save_path":"绝对路径"}}
web.download_image(url, save_path)
  — 下载图片到本地; args: {{"url":"图片直链URL","save_path":"绝对路径.png"}}
web.search_and_extract(query, num_results)
  — 搜索+抓取一步到位; args: {{"query":"搜索词","num_results":3}}

## 键盘交互
hotkey.send(keys, window_title)
  — 发送键盘快捷键; args: {{"keys":"如CTRL+C, ENTER, F, SPACE","window_title":"窗口名(可选)"}}
  — window_title可选, 填写后会先聚焦到对应窗口
clipboard.paste(text, window_title)
  — 通过剪贴板粘贴文字; args: {{"text":"内容","window_title":"窗口名(可选)"}}

## 窗口管理
window.focus(title_contains, maximize)
  — 聚焦到指定窗口; args: {{"title_contains":"窗口标题关键词","maximize":true}}
window.list()
  — 列出所有可见窗口; args: {{}}
window.foreground()
  — 获取当前前台窗口信息; args: {{}}

## 屏幕
screen.capture(monitor)
  — 截取屏幕截图; args: {{"monitor":0}}
screen.info()
  — 获取屏幕分辨率/DPI/光标位置; args: {{}}

## Office文档（纯程序化，不需要启动桌面应用！）

### Word
office.create_docx(path, content)
  — 创建Word文档; content是block列表:
  heading:   {{"type":"heading","text":"标题","level":1}}
  paragraph: {{"type":"paragraph","text":"正文","bold":true,"italic":false,"font_size":12,"color":"#333","align":"center"}}
  table:     {{"type":"table","headers":["列1","列2"],"rows":[["A","B"]],"col_widths_cm":[5,8]}}
  list:      {{"type":"list","items":["a","b"],"ordered":false}}
  image:     {{"type":"image","path":"绝对路径.png","width_cm":15}}
  page_break:{{"type":"page_break"}}
office.read_docx(path)
  — 读取Word文档内容; args: {{"path":"绝对路径"}}
  — 返回 {{"paragraphs":["段1","段2"],"full_text":"..."}}

### Excel
office.create_xlsx(path, sheets)
  — 从头创建Excel; 每个sheet支持:
  基础: {{"name":"Sheet1","headers":["A","B"],"rows":[[1,2]],"column_widths":[20],"freeze_row":1}}
  公式: "formulas":{{"C2":"=SUM(A2:B2)","C3":"=A3*B3"}}
  样式: "styles":{{"A1:B1":{{"bold":true,"fill":"#4472C4","font_color":"#FFF","number_format":"#,##0","align":"center","border":true}}}}
  合并: "merge_cells":["A1:C1"]
  筛选: "auto_filter":"A1:D20"
  验证: "data_validation":{{"B2:B100":{{"type":"list","values":["Yes","No"]}}}}
  条件: "conditional_format":[{{"range":"C2:C100","type":"cell","op":">","val":90,"fill":"#00B050"}}]
  图表: "charts":[{{"type":"bar","title":"图表","data":"B1:B10","cats":"A1:A10","position":"E2"}}]

office.read_xlsx(path, sheet_name)
  — 读取已有Excel; args: {{"path":"绝对路径","sheet_name":"Sheet1(可选)"}}
  — 返回 {{"sheets":[{{"name":"Sheet1","headers":[...],"rows":[...],"max_row":N,"max_column":N}}]}}

office.modify_xlsx(path, operations, sheet_name)
  — 修改已有Excel; args: {{"path":"绝对路径","operations":[操作列表],"sheet_name":"Sheet1(可选)"}}
  — 支持的操作类型:
  set_cell:    {{"type":"set_cell","cell":"A1","value":"Hello"}}
  set_cells:   {{"type":"set_cells","cells":{{"A1":"v1","B2":"v2"}}}}
  set_formula: {{"type":"set_formula","cell":"C2","formula":"=SUM(A2:B2)"}}
  set_formulas:{{"type":"set_formulas","formulas":{{"C2":"=SUM(A2:B2)","C3":"=A3*B3"}}}}
  append_rows: {{"type":"append_rows","rows":[[1,2,3],[4,5,6]]}}
  insert_rows: {{"type":"insert_rows","row":5,"count":2}}
  delete_rows: {{"type":"delete_rows","row":5,"count":2}}
  insert_cols: {{"type":"insert_cols","col":3,"count":1}}
  delete_cols: {{"type":"delete_cols","col":3,"count":1}}
  set_col_width: {{"type":"set_col_width","col":"A","width":20}}
  set_row_height: {{"type":"set_row_height","row":1,"height":30}}
  set_style:   {{"type":"set_style","range":"A1:B5","bold":true,"fill":"#4472C4","font_color":"#FFF","align":"center","border":true}}
  merge:       {{"type":"merge","range":"A1:C1"}}
  unmerge:     {{"type":"unmerge","range":"A1:C1"}}
  auto_filter: {{"type":"auto_filter","range":"A1:D20"}}
  add_chart:   {{"type":"add_chart","chart_type":"bar","title":"T","data":"B1:B10","cats":"A1:A10","position":"E2"}}
  rename_sheet:{{"type":"rename_sheet","new_name":"Data"}}
  add_sheet:   {{"type":"add_sheet","name":"Sheet2"}}
  — 可以在一次调用中组合多个操作

### PPT
office.create_pptx(path, slides)
  — 创建PPT; 简单格式: {{"title":"标题","body":["要点1","要点2"]}}
  富格式: {{"layout":"blank","background":"#1F2937","elements":[
  {{"type":"textbox","text":"标题","left":2,"top":1,"width":20,"height":3,"font_size":36,"bold":true,"color":"#FFF","align":"center","font":"Arial"}},
  {{"type":"shape","shape":"rectangle","left":1,"top":5,"width":8,"height":4,"fill":"#4472C4","text":"标签"}},
  {{"type":"table","headers":["A","B"],"rows":[["1","2"]],"left":1,"top":10,"width":22,"height":6}},
  {{"type":"image","path":"绝对路径.png","left":5,"top":3,"width":15}},
  {{"type":"chart","chart_type":"bar","title":"图表","categories":["Q1","Q2"],"series":[{{"name":"销售","values":[100,200]}}],"left":2,"top":5,"width":20,"height":12}}
  ]}}
  (所有left/top/width/height单位为cm; shape支持: rectangle,oval,triangle,diamond,arrow_right,star,cloud等)

### PDF导出
office.docx_to_pdf(input_path, output_path) — Word转PDF
office.xlsx_to_pdf(input_path, output_path) — Excel转PDF
office.pptx_to_pdf(input_path, output_path) — PPT转PDF"""

# ── JSON Schemas ──

TASK_SPEC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "goal": {"type": "string"},
        "original_instruction": {"type": "string"},
        "artifacts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "artifact_id": {"type": "string"},
                    "type": {"type": "string", "enum": ["file", "url", "window", "text", "application", "search_result"]},
                    "format": {"type": "string"},
                    "suggested_name": {"type": "string"},
                    "final_path": {"type": "string"},
                    "must_exist_after": {"type": "boolean"},
                    "search_query": {"type": "string"},
                },
                "required": ["artifact_id", "type"],
            },
        },
        "acceptance": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["file_exists", "file_contains", "browser_opened", "window_title_contains", "process_running", "custom"]},
                    "ref": {"type": "string"},
                },
                "required": ["type", "ref"],
            },
        },
    },
    "required": ["goal"],
}

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "phases": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "steps": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "actions": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "tool": {"type": "string"},
                                            "args": {"type": "object"},
                                            "desc": {"type": "string"},
                                            "verify": {"type": "string", "enum": ["result", "none"]},
                                        },
                                        "required": ["tool", "desc"],
                                    },
                                },
                            },
                            "required": ["title", "actions"],
                        },
                    },
                },
                "required": ["title", "steps"],
            },
        },
    },
    "required": ["phases"],
}

REFLECTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "completed": {"type": "boolean"},
        "observation": {"type": "string"},
        "needs_replan": {"type": "boolean"},
        "suggestion": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": ["completed", "observation", "confidence"],
}

DIAGNOSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "diagnosis": {"type": "string"},
        "suggestion": {"type": "string"},
        "should_replan": {"type": "boolean"},
    },
    "required": ["diagnosis", "suggestion", "should_replan"],
}

# ── System prompts ──

NORMALIZER_PROMPT = """\
你是Windows桌面任务自动化系统的指令归一化器。将用户指令解析为结构化TaskSpec JSON。

字段规范：
- goal: 一句话重述核心目标
- artifacts: 涉及的文件/URL/窗口/应用
  - type=file: 本地文件, 设置final_path为完整路径
  - type=url: 确切URL
  - type=search_result: 需搜索的主题, 设置search_query
- acceptance: 验收条件（file_exists/browser_opened/window_title_contains等）

关键规则：
- 用户提到的名称/搜索词必须完整保留为一个artifact，不得拆分。\
例如"搜索Vedal和Neuro-sama"中"Vedal和Neuro-sama"是一个UP主名称，\
生成一个search_result，search_query="Vedal和Neuro-sama"，不能拆成两个。\
判断依据：如果原文中用"和/与/&/and"连接的词组作为一个整体出现在搜索/查找语境中，就是一个搜索词。
- 涉及互联网的任务一律归类为需要web工具的任务，不必区分具体类别，规划器会处理。

- 应用类型artifact的名称必须用**简短命令名**，不要猜测完整安装路径：\
VS Code → "code"，记事本 → "notepad"，画图 → "mspaint"，Chrome → "chrome"，\
Word → "winword"，Excel → "excel"，PowerPoint → "powerpnt"。\
系统会自动从PATH中解析出正确的可执行文件路径，绝不要编造完整路径。

环境：用户={username}，桌面={desktop_path}，系统=Windows
默认路径前缀：{desktop_path}"""

PLANNER_PROMPT = """\
你是Windows桌面任务自动化规划器。将任务分解为三层结构的JSON计划。

## 输出结构
Phase（阶段）→ Step（步骤）→ Action（动作）
- 每个Phase按功能分组（如"文件操作"、"浏览器操作"）
- 每个Step是阶段内的一个逻辑步骤
- 每个Action是一次具体的工具调用，必须指定tool和args

## 可用工具
{skill_list}

## 数据传递机制（非常重要！）
执行器会捕获每个action的输出。后续action可以在args中用模板引用：
- `{{{{prev}}}}` = 上一个**数据产出**action的输出（fs.ensure_dir/os.open_with_default等工具型action不会更新prev）
- `{{{{output:N.M.K}}}}` = 第N阶段第M步骤第K个action的文本输出（**推荐用于跨步骤引用**）
- `{{{{output:N.M.K:url}}}}` = 第N阶段第M步骤第K个action返回的**主要URL**（web.research / web.search 有此字段）
- `{{{{output:N.M.K:path}}}}` = 第N阶段第M步骤第K个action返回的**文件路径**（下载类工具有此字段）

**重要**：
- 当数据产出action和使用action之间有fs.ensure_dir等操作时，**必须用{{{{output:N.M.K}}}}**而不是{{{{prev}}}}。
- {{{{prev}}}}和{{{{output}}}}是**纯文本替换**，不支持任何方法调用（如.replace()/.split()等）。
- 需要对文本做处理（替换、截取等）时，用shell.run_command执行PowerShell命令完成。
- 例如替换文件中的文本：`shell.run_command({{"command":"powershell -Command \"(Get-Content 'path') -replace 'old','new' | Set-Content 'path'\""}})`

### 各工具输出值（决定{{{{prev}}}}和{{{{output}}}}的内容）
| 工具 | {{{{output}}}} = | {{{{output:url}}}} = |
|------|--------------|-----------------|
| shell.run_command | stdout文本 | - |
| web.search | **第一个搜索结果的URL** | 同 |
| web.fetch_content | 提取的正文文本 | - |
| web.research | 研究结果文本（Markdown格式） | **发现的主要URL** |
| web.download_file | 保存的绝对路径 | - |
| web.screenshot | 截图保存路径 | - |
| fs.read_file | 文件内容 | - |

### 示例：获取系统信息并写入文件
```json
{{
  "phases": [{{
    "title": "获取并保存信息",
    "steps": [
      {{"title": "获取系统信息", "actions": [
        {{"tool": "shell.run_command", "args": {{"command": "powershell -Command \"...\""}} , "desc": "获取信息"}}
      ]}},
      {{"title": "写入文件", "actions": [
        {{"tool": "fs.ensure_dir", "args": {{"path": "C:/Users/explo/Desktop/test"}}, "desc": "确保目录"}},
        {{"tool": "fs.write_file", "args": {{"path": "C:/Users/explo/Desktop/test/info.txt", "content": "信息：{{{{output:1.1.1}}}}"}}, "desc": "写入文件，引用phase1 step1 action1的输出"}}
      ]}}
    ]
  }}]
}}
```
注意：write_file用的是{{{{output:1.1.1}}}}而不是{{{{prev}}}}，因为中间有ensure_dir。

## 规则
1. **最高优先级：程序化工具**。office.* 直接生成/读取/修改文件。fs.* 直接操作文件。shell.* 执行命令。不需要启动桌面应用
2. 每个Action只做一件事
3. **所有路径必须是绝对路径**（以盘符开头如 C:/），使用正斜杠/。桌面路径是 {desktop_path}。例如 "桌面LV_Test" = "{desktop_path}/LV_Test"
4. **Office文档必须用office.*工具操作**：
   - 从零创建: office.create_docx/create_xlsx/create_pptx
   - 读取已有: office.read_docx/read_xlsx
   - 修改已有Excel: office.modify_xlsx（支持设置单元格、公式、行列增删、样式等）
   - 绝不要用os.start_process启动Word/Excel/PowerPoint
5. **前置条件保障**：在打开文件(os.open_with_default)之前，必须确保文件已存在
6. **互联网相关任务 — 全部通过web工具+browser.open_url完成**：
   A) **信息获取**（目标是得到数据/文本/URL）：
      - 收集信息/写入文件: **web.research(goal="...")**
      - 需要获取URL后在浏览器打开: **web.search(query="...")**
      - 已知确切URL取正文: web.fetch_content(url="https://...")
      - 需要URL的场景绝不能用web.research的{{{{output}}}}作为URL！必须用web.search或{{{{output:N.M.K:url}}}}
   B) **网站导航**（目标是在浏览器中打开特定页面）：
      - **核心原则：先搜完，后打开！** 所有搜索和中间页面解析在 web.* 工具中完成
      - `browser.open_url` **只在最终目标页面时调用一次**，绝不在中间步骤重复调用
      - 需要多步定位时（如找UP主→找视频列表→找具体视频），用 **web.research** 一步到位
      - 简单的已知URL直达：用 **web.search** 获取URL，然后 **browser.open_url** 打开
      - **禁止**对中间页面调用browser.open_url（如先开主页、再开空间、再开视频列表）
7. **只能使用上方列出的工具**。禁止编造不存在的工具名。禁止编造URL
8. **content参数必须写完整实际内容**，绝不能为空或写占位符。动态值用 {{{{prev}}}} 引用
9. 尽量减少步骤数，能合并的操作合并到同一个step中
10. **视频/媒体操作用键盘快捷键**：\
全屏 → hotkey.send "F"；暂停/播放 → hotkey.send "SPACE"；退出全屏 → hotkey.send "ESCAPE"；\
静音 → hotkey.send "M"；音量调节 → hotkey.send "UP"/"DOWN"
11. **打开网页必须用browser.open_url**：绝不能用os.start_process启动浏览器。browser.open_url会自动在浏览器中打开URL
12. **文件移动/重命名**：使用 fs.move_file(src, dst)，不要用shell命令
13. **搜索词必须完整保留为一个整体**：用户指定的名称、关键词是不可分割的整体，不能拆分
14. **office.create_* 必须包含 path 参数**。同一个文件只调用一次 create_*，不要重复创建。先 create 再 to_pdf
15. **create_xlsx 支持内建公式**：用 "formulas":{{"C11":"=SUM(C2:C10)"}} 添加公式。对已有文件添加公式用 office.modify_xlsx
16. **压缩文件用 shell.run_command**：\
`shell.run_command({{"command":"Compress-Archive -Path 'C:/src' -DestinationPath 'C:/out.zip' -Force"}})`
17. **获取系统信息用 shell.run_command**：不要用 os.start_process 启动 ms-settings。\
用 PowerShell WMI 命令获取: Get-WmiObject Win32_ComputerSystem / Win32_OperatingSystem 等
18. **运行脚本用 shell.run_command**：\
`shell.run_command({{"command":"python script.py","working_directory":"C:/project"}})`
19. **替换文件内容**：用 shell.run_command + PowerShell -replace，或 fs.read_file + fs.write_file。\
例如：`shell.run_command({{"command":"(Get-Content 'path' -Raw) -replace 'old','new' | Set-Content 'path' -NoNewline"}})`
20. **修改已有Excel**: 用 office.modify_xlsx，不要用 shell.run_command + PowerShell COM。\
例如添加公式: `office.modify_xlsx({{"path":"...","operations":[{{"type":"set_formula","cell":"C2","formula":"=SUM(A2:B2)"}}]}})` \
例如追加行: `office.modify_xlsx({{"path":"...","operations":[{{"type":"append_rows","rows":[[1,2,3]]}}]}})` \
例如设置样式: `office.modify_xlsx({{"path":"...","operations":[{{"type":"set_style","range":"A1:B1","bold":true,"fill":"#4472C4"}}]}})` 

## 典型场景的正确做法

### 场景1：创建Word文档（含标题+表格+PDF导出）
```json
{{"phases":[{{"title":"创建文档","steps":[{{"title":"生成Word","actions":[
  {{"tool":"office.create_docx","args":{{"path":"{desktop_path}/report.docx","content":[
    {{"type":"heading","text":"测试报告","level":1}},
    {{"type":"table","headers":["模块","状态"],"rows":[["Web","通过"],["文件","通过"]]}}
  ]}},"desc":"创建Word文档"}},
  {{"tool":"office.docx_to_pdf","args":{{"input_path":"{desktop_path}/report.docx","output_path":"{desktop_path}/report.pdf"}},"desc":"转PDF"}}
]}}]}}]}}
```

### 场景2：编辑已有文件
```json
{{"phases":[{{"title":"编辑","steps":[
  {{"title":"追加内容","actions":[
    {{"tool":"fs.read_file","args":{{"path":"{desktop_path}/notes.md"}},"desc":"读取现有内容"}},
    {{"tool":"fs.write_file","args":{{"path":"{desktop_path}/notes.md","content":"{{{{prev}}}}\\n新增内容"}},"desc":"追加内容并写回"}}
  ]}}
]}}]}}
```

### 场景3：互联网研究+写入文件（不知道URL，需要搜索和多步提取）
```json
{{"phases":[{{"title":"研究并保存","steps":[
  {{"title":"多步研究","actions":[
    {{"tool":"web.research","args":{{"goal":"找到 UI-TARS 的 GitHub 仓库，获取 Star 数、License 类型、以及 Issues 列表中最新的一条 issue 标题","save_dir":"{desktop_path}/LV_Test/docs"}},"desc":"研究 UI-TARS 仓库信息"}}
  ]}},
  {{"title":"保存结果","actions":[
    {{"tool":"fs.ensure_dir","args":{{"path":"{desktop_path}/LV_Test/docs"}},"desc":"确保目录"}},
    {{"tool":"fs.write_file","args":{{"path":"{desktop_path}/LV_Test/docs/ui_tars_info.txt","content":"{{{{output:1.1.1}}}}"}},"desc":"写入研究结果"}}
  ]}}
]}}]}}
```
注意：web.research的{{{{output}}}}是**文本**，适合写入文件。

### 场景4：搜索并下载图片→重命名→打开
```json
{{"phases":[{{"title":"搜索下载并查看","steps":[
  {{"title":"搜索并下载","actions":[
    {{"tool":"web.research","args":{{"goal":"搜索 Wikimedia Commons flower icon PNG，找到并下载一张 PNG 图片","save_dir":"{desktop_path}/LV_Test/images"}},"desc":"搜索并下载花朵图标"}}
  ]}},
  {{"title":"重命名并打开","actions":[
    {{"tool":"shell.run_command","args":{{"command":"powershell -Command \"$f = Get-ChildItem '{desktop_path}/LV_Test/images' -Filter *.png | Select-Object -First 1; if($f){{Rename-Item $f.FullName 'flower_icon.png' -Force; Write-Output $f.Name}}\""}},"desc":"重命名为flower_icon.png"}},
    {{"tool":"os.open_with_default","args":{{"path":"{desktop_path}/LV_Test/images/flower_icon.png"}},"desc":"打开图片"}}
  ]}}
]}}]}}
```

### 场景5：打开网页+浏览器内截图（需要先获取URL再打开）
```json
{{"phases":[{{"title":"获取并截图","steps":[
  {{"title":"搜索获取URL","actions":[
    {{"tool":"web.research","args":{{"goal":"找到 arXiv 上关于 OSWorld 的论文页面URL和PDF下载URL"}},"desc":"搜索论文"}}
  ]}},
  {{"title":"截图PDF页面","actions":[
    {{"tool":"web.screenshot","args":{{"url":"{{{{output:1.1.1:url}}}}","save_path":"{desktop_path}/LV_Test/images/paper.png"}},"desc":"截图论文页面"}}
  ]}}
]}}]}}
```
注意：用{{{{output:1.1.1:url}}}}获取研究过程中发现的主要URL，而不是{{{{output:1.1.1}}}}（那是文本）。

### 场景6：在浏览器中搜索并观看视频（先搜完，后打开）
**正确做法**：用 web.research 一次完成多步搜索，得到最终视频URL后再打开浏览器
```json
{{"phases":[{{"title":"搜索并播放视频","steps":[
  {{"title":"多步搜索定位最终视频","actions":[
    {{"tool":"web.research","args":{{"goal":"在bilibili找到UP主Vedal和Neuro-sama的个人空间，进入其视频列表，找到按最新发布排序的第一个视频的完整播放页URL"}},"desc":"多步搜索定位最新视频URL"}}
  ]}},
  {{"title":"打开视频并全屏暂停","actions":[
    {{"tool":"browser.open_url","args":{{"url":"{{{{output:1.1.1:url}}}}"}},"desc":"打开最终视频播放页"}},
    {{"tool":"hotkey.send","args":{{"keys":"F"}},"desc":"全屏"}},
    {{"tool":"hotkey.send","args":{{"keys":"SPACE"}},"desc":"暂停"}}
  ]}}
]}}]}}
```
**关键**：browser.open_url只调用一次，用于打开最终目标页面。所有中间导航（找UP主→找空间→找视频列表→找具体视频）都在web.research内部完成。
**错误做法**：搜索一次→browser.open_url打开空间→搜索一次→browser.open_url打开视频列表→再搜索→再打开。这样会导致多次无意义的浏览器跳转。

### 场景7：代码编辑
```json
{{"phases":[{{"title":"代码编辑","steps":[
  {{"title":"创建文件并编写","actions":[
    {{"tool":"fs.ensure_dir","args":{{"path":"{desktop_path}/LV_Test/scripts"}},"desc":"确保scripts目录"}},
    {{"tool":"fs.write_file","args":{{"path":"{desktop_path}/LV_Test/scripts/hello.py","content":"print('Hello')\\nimport os\\nos.makedirs('data', exist_ok=True)\\nwith open('data/hello.txt','w') as f: f.write('Hello')"}},"desc":"写Python文件"}}
  ]}},
  {{"title":"运行脚本","actions":[
    {{"tool":"shell.run_command","args":{{"command":"cd {desktop_path}/LV_Test && python scripts/hello.py"}},"desc":"运行脚本"}}
  ]}}
]}}]}}
```
注意：能用fs/shell程序化完成的优先程序化。

## 任务信息
{context}"""


class Planner:
    """Task planner using Ollama LLM."""

    def __init__(self, ollama: Any, desktop_path: str = "",
                 username: str = "") -> None:
        self.ollama = ollama
        self.desktop_path = desktop_path
        self.username = username

    async def normalize(self, instruction: str,
                        on_thinking: Any = None) -> dict[str, Any]:
        """Convert free-form instruction to structured TaskSpec."""
        system = NORMALIZER_PROMPT.format(
            username=self.username or "User",
            desktop_path=self.desktop_path,
        )
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": instruction},
        ]
        raw = await self.ollama.chat(messages, schema=TASK_SPEC_SCHEMA, temperature=0.1,
                                     on_thinking=on_thinking)
        try:
            spec = json.loads(extract_json(raw))
        except (json.JSONDecodeError, TypeError):
            logger.warning("normalize parse failed: %s", raw[:300])
            spec = {"goal": instruction, "artifacts": [], "acceptance": []}

        # Always preserve the full original instruction — the planner needs it
        spec["original_instruction"] = instruction
        return spec

    async def plan(self, task_spec: dict[str, Any],
                   on_thinking: Any = None) -> list[dict[str, Any]]:
        """Generate three-level execution plan, then validate and refine."""
        phases = await self._generate_raw_plan(task_spec, on_thinking)
        phases = await self._validate_and_refine(phases, task_spec=task_spec)
        return phases

    async def _generate_raw_plan(self, task_spec: dict[str, Any],
                                  on_thinking: Any = None) -> list[dict[str, Any]]:
        """Generate initial plan via LLM."""
        context_parts = [f"目标: {task_spec.get('goal', '')}"]
        artifacts = task_spec.get("artifacts", [])
        if artifacts:
            context_parts.append("产物:")
            for a in artifacts:
                line = f"  - {a.get('artifact_id', '?')}: type={a.get('type', '?')}"
                if a.get("final_path"):
                    line += f", path={a['final_path']}"
                if a.get("search_query"):
                    line += f", query={a['search_query']}"
                if a.get("format"):
                    line += f", format={a['format']}"
                context_parts.append(line)

        system = PLANNER_PROMPT.format(
            skill_list=SKILL_LIST,
            context="\n".join(context_parts),
            desktop_path=self.desktop_path,
        )

        original = task_spec.get("original_instruction", "") or task_spec.get("goal", "")

        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": original},
        ]
        raw = await self.ollama.chat(messages, schema=PLAN_SCHEMA, temperature=0.3,
                                     num_predict=4096, num_ctx=8192,
                                     on_thinking=on_thinking)
        phases = self._parse_plan(raw)

        # Retry once if plan is empty (LLM may have looped in reasoning)
        if not phases:
            logger.warning("Plan parse failed, retrying with higher temperature")
            # Add explicit instruction to break the loop
            messages.append({"role": "assistant", "content": raw[:200] if raw else ""})
            messages.append({"role": "user", "content":
                "你的上一个回复没有生成有效的JSON计划。"
                "请立即输出JSON，不要再做分析。"
                "直接输出 {\"phases\":[...]} 格式的计划。"
            })
            raw2 = await self.ollama.chat(messages, schema=PLAN_SCHEMA,
                                          temperature=0.5,
                                          num_predict=4096, num_ctx=8192)
            phases = self._parse_plan(raw2)

        return phases

    # ── Plan Validation & Refinement ────────────────────────────────────

    async def _validate_and_refine(self, phases: list[dict[str, Any]],
                                    max_rounds: int = 2, *,
                                    task_spec: dict[str, Any] | None = None,
                                    ) -> list[dict[str, Any]]:
        """Multi-round plan validation:
        extract → compare → auto-fix → LLM-fix → iterate.
        """
        if not phases:
            return phases

        known = self._known_tools()

        for round_idx in range(1, max_rounds + 1):
            issues = self._detect_issues(phases, known, task_spec=task_spec)
            if not issues:
                logger.info("Plan validation passed (round %d)", round_idx)
                break

            logger.info("Plan validation: %d issue(s) found (round %d): %s",
                        len(issues), round_idx,
                        [(i["id"], i["type"]) for i in issues])

            # Layer 1: programmatic auto-fix
            phases, auto_fixed = self._auto_fix(phases, issues, known)
            remaining = [i for i in issues if i["id"] not in auto_fixed]
            if not remaining:
                logger.info("All %d issue(s) auto-fixed", len(auto_fixed))
                break

            # Layer 2: focused LLM correction for remaining issues
            logger.info("%d issue(s) need LLM fix", len(remaining))
            phases = await self._llm_fix(phases, remaining, known,
                                         task_spec=task_spec)

        # Post-processing: remove redundant actions
        phases = self._post_clean(phases)
        return phases

    @staticmethod
    def _post_clean(phases: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Remove redundant or no-op actions from the plan."""
        _NOOP_URLS = {"about:blank", "about:newtab", "chrome://newtab"}

        for phase in phases:
            for step in phase.get("steps", []):
                actions = step.get("actions", [])
                cleaned: list[dict[str, Any]] = []
                for action in actions:
                    tool = action.get("tool", "")
                    args = action.get("args") or {}
                    # Skip browser.open_url(about:blank) — it's a no-op
                    # since the next open_url will create a new tab anyway
                    if tool == "browser.open_url":
                        url = str(args.get("url", "")).strip().lower()
                        if url in _NOOP_URLS:
                            logger.info("Post-clean: removed no-op %s(%s)",
                                        tool, url)
                            continue
                    cleaned.append(action)
                step["actions"] = cleaned

            # Remove empty steps
            phase["steps"] = [
                s for s in phase.get("steps", [])
                if s.get("actions")
            ]

        # Remove empty phases
        return [p for p in phases if p.get("steps")]

    @staticmethod
    def _known_tools() -> set[str]:
        """Derive the known tool set from SKILL_MAP + SKILL_LIST.

        Uses SKILL_MAP (the executor's canonical tool registry) as the
        primary source, plus parses SKILL_LIST for any extras.
        """
        from src.executor import SKILL_MAP
        tools: set[str] = set(SKILL_MAP.keys())
        # Also parse SKILL_LIST for tools mentioned anywhere
        for m in re.finditer(r"(\w+\.\w+)\s*\(", SKILL_LIST):
            tools.add(m.group(1))
        # browser.open_url is handled directly in executor (CDP logic)
        tools.add("browser.open_url")
        return tools

    @staticmethod
    def _detect_issues(
        phases: list[dict[str, Any]],
        known: set[str],
        *,
        task_spec: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Programmatic issue detection — no hard rules, just structural checks."""
        issues: list[dict[str, Any]] = []

        # Build index of all action IDs and their tools
        action_ids: set[str] = set()
        action_tool: dict[str, str] = {}
        for pi, phase in enumerate(phases):
            for si, step in enumerate(phase.get("steps", [])):
                for ai, action in enumerate(step.get("actions", [])):
                    aid = f"{pi + 1}.{si + 1}.{ai + 1}"
                    action_ids.add(aid)
                    action_tool[aid] = action.get("tool", "")

        # Scan every action
        for pi, phase in enumerate(phases):
            for si, step in enumerate(phase.get("steps", [])):
                for ai, action in enumerate(step.get("actions", [])):
                    aid = f"{pi + 1}.{si + 1}.{ai + 1}"
                    tool = action.get("tool", "")
                    args = action.get("args") or {}

                    # 1) Unknown tool
                    if tool and tool not in known:
                        issues.append({
                            "id": f"unk_{aid}", "type": "unknown_tool",
                            "action_id": aid, "tool": tool,
                            "pi": pi, "si": si, "ai": ai,
                        })

                    # Inspect string arguments for template issues
                    for key, val in (args.items() if isinstance(args, dict) else []):
                        if not isinstance(val, str):
                            continue

                        # 2) Template references a non-existent action
                        for m in re.finditer(r"\{\{output:([^}:]+)", val):
                            ref = m.group(1).strip()
                            if ref not in action_ids:
                                issues.append({
                                    "id": f"ref_{aid}_{key}", "type": "bad_ref",
                                    "action_id": aid, "ref": ref, "key": key,
                                    "pi": pi, "si": si, "ai": ai,
                                })

                        # 2b) Invalid template expressions (e.g. {{$prev.replace(...)}})
                        if re.search(r"\{\{\$?\w+\.\w+\(", val):
                            issues.append({
                                "id": f"badtpl_{aid}_{key}",
                                "type": "bad_template_expr",
                                "action_id": aid, "key": key,
                                "pi": pi, "si": si, "ai": ai,
                            })

                        # 2c) Path args with illegal characters (comma in path)
                        if key == "path" and "," in val and not val.startswith("{{"):
                            issues.append({
                                "id": f"badpath_{aid}_{key}",
                                "type": "bad_path_char",
                                "action_id": aid, "key": key,
                                "pi": pi, "si": si, "ai": ai,
                            })

                        # 3) web.research output used as URL without :url
                        if key == "url":
                            for m in re.finditer(
                                r"\{\{output:(\d+\.\d+\.\d+)\}\}", val
                            ):
                                ref_id = m.group(1)
                                if action_tool.get(ref_id) == "web.research":
                                    issues.append({
                                        "id": f"urltext_{aid}", "type": "url_text",
                                        "action_id": aid, "ref": ref_id, "key": key,
                                        "pi": pi, "si": si, "ai": ai,
                                    })

                    # 4) os.start_process used to open a URL / launch browser
                    if tool == "os.start_process":
                        exe = str(args.get("executable", "")).lower()
                        proc_args = args.get("args", [])
                        proc_args_str = " ".join(
                            str(a) for a in proc_args
                        ).lower() if proc_args else ""
                        has_url = any(
                            s.startswith("http") for s in
                            ([exe] + (proc_args if isinstance(proc_args, list) else []))
                            if isinstance(s, str)
                        )
                        is_browser = any(
                            b in exe for b in
                            ("chrome", "edge", "firefox", "browser", "msedge")
                        )
                        if is_browser or has_url:
                            issues.append({
                                "id": f"browser_{aid}",
                                "type": "browser_via_process",
                                "action_id": aid,
                                "pi": pi, "si": si, "ai": ai,
                            })

        # 5) office.*_to_pdf without a prior create action for the source file
        _CONVERT_TO_CREATE = {
            "office.docx_to_pdf": "office.create_docx",
            "office.xlsx_to_pdf": "office.create_xlsx",
            "office.pptx_to_pdf": "office.create_pptx",
        }
        all_tools_in_plan: set[str] = set()
        for pi2, phase2 in enumerate(phases):
            for si2, step2 in enumerate(phase2.get("steps", [])):
                for ai2, act2 in enumerate(step2.get("actions", [])):
                    all_tools_in_plan.add(act2.get("tool", ""))

        for pi2, phase2 in enumerate(phases):
            for si2, step2 in enumerate(phase2.get("steps", [])):
                for ai2, act2 in enumerate(step2.get("actions", [])):
                    t2 = act2.get("tool", "")
                    a2 = act2.get("args") or {}
                    if t2 in _CONVERT_TO_CREATE:
                        expected_create = _CONVERT_TO_CREATE[t2]
                        if expected_create not in all_tools_in_plan:
                            src = (a2.get("input_path", "")
                                   or a2.get("path", "")
                                   or a2.get("src", "") or "")
                            aid2 = f"{pi2+1}.{si2+1}.{ai2+1}"
                            issues.append({
                                "id": f"missing_create_{aid2}",
                                "type": "missing_create_before_convert",
                                "action_id": aid2, "tool": t2,
                                "expected_create": expected_create,
                                "source_path": src,
                                "pi": pi2, "si": si2, "ai": ai2,
                            })

        # 6) Duplicate consecutive actions within the same step
        for pi2, phase2 in enumerate(phases):
            for si2, step2 in enumerate(phase2.get("steps", [])):
                acts = step2.get("actions", [])
                seen_sigs: set[str] = set()
                for ai2, act2 in enumerate(acts):
                    sig = json.dumps(
                        {"tool": act2.get("tool"), "args": act2.get("args")},
                        sort_keys=True, ensure_ascii=False)
                    if sig in seen_sigs:
                        aid2 = f"{pi2+1}.{si2+1}.{ai2+1}"
                        issues.append({
                            "id": f"dup_{aid2}",
                            "type": "duplicate_action",
                            "action_id": aid2,
                            "pi": pi2, "si": si2, "ai": ai2,
                        })
                    else:
                        seen_sigs.add(sig)

        # 7) fs.write_file targeting .docx/.xlsx/.pptx — should use office.create_*
        _EXT_TO_CREATE = {
            ".docx": "office.create_docx",
            ".xlsx": "office.create_xlsx",
            ".pptx": "office.create_pptx",
        }
        for pi2, phase2 in enumerate(phases):
            for si2, step2 in enumerate(phase2.get("steps", [])):
                for ai2, act2 in enumerate(step2.get("actions", [])):
                    t2 = act2.get("tool", "")
                    if t2 != "fs.write_file":
                        continue
                    a2 = act2.get("args") or {}
                    fpath = str(a2.get("path", "")).lower()
                    for ext, create_tool in _EXT_TO_CREATE.items():
                        if fpath.endswith(ext):
                            aid2 = f"{pi2+1}.{si2+1}.{ai2+1}"
                            issues.append({
                                "id": f"wrong_write_{aid2}",
                                "type": "write_file_for_office",
                                "action_id": aid2, "tool": t2,
                                "expected_tool": create_tool,
                                "ext": ext,
                                "path": a2.get("path", ""),
                                "pi": pi2, "si": si2, "ai": ai2,
                            })
                            break

        # 8) office.create_* missing required "path" argument
        _CREATE_TOOLS = {"office.create_docx", "office.create_xlsx", "office.create_pptx"}
        for pi2, phase2 in enumerate(phases):
            for si2, step2 in enumerate(phase2.get("steps", [])):
                for ai2, act2 in enumerate(step2.get("actions", [])):
                    t2 = act2.get("tool", "")
                    if t2 not in _CREATE_TOOLS:
                        continue
                    a2 = act2.get("args") or {}
                    if not a2.get("path"):
                        aid2 = f"{pi2+1}.{si2+1}.{ai2+1}"
                        issues.append({
                            "id": f"nopath_{aid2}",
                            "type": "create_missing_path",
                            "action_id": aid2, "tool": t2,
                            "pi": pi2, "si": si2, "ai": ai2,
                        })

        # 9) Duplicate create_* for the same output path — keep only first
        _seen_create_paths: dict[str, str] = {}  # path → first action_id
        for pi2, phase2 in enumerate(phases):
            for si2, step2 in enumerate(phase2.get("steps", [])):
                for ai2, act2 in enumerate(step2.get("actions", [])):
                    t2 = act2.get("tool", "")
                    if t2 not in _CREATE_TOOLS:
                        continue
                    a2 = act2.get("args") or {}
                    cpath = str(a2.get("path", "")).lower()
                    if not cpath:
                        continue
                    aid2 = f"{pi2+1}.{si2+1}.{ai2+1}"
                    if cpath in _seen_create_paths:
                        issues.append({
                            "id": f"dupcreate_{aid2}",
                            "type": "duplicate_create",
                            "action_id": aid2, "tool": t2,
                            "first_id": _seen_create_paths[cpath],
                            "path": cpath,
                            "pi": pi2, "si": si2, "ai": ai2,
                        })
                    else:
                        _seen_create_paths[cpath] = aid2

        # 10) Artifact-plan mismatch: task needs an office file but the
        #    plan doesn't contain the matching create_* tool.  The LLM
        #    sometimes reasons correctly ("use create_pptx") but emits
        #    a completely different tool in the JSON (e.g. docx_to_pdf).
        _EXT_TOOL = {
            ".docx": "office.create_docx",
            ".xlsx": "office.create_xlsx",
            ".pptx": "office.create_pptx",
        }
        if task_spec:
            artifacts = task_spec.get("artifacts") or []
            for art in artifacts:
                fpath = str(art.get("final_path", "")).lower()
                for ext, required_tool in _EXT_TOOL.items():
                    if fpath.endswith(ext) and required_tool not in all_tools_in_plan:
                        issues.append({
                            "id": f"missing_artifact_tool_{ext}",
                            "type": "missing_artifact_tool",
                            "artifact_path": art.get("final_path", ""),
                            "ext": ext,
                            "required_tool": required_tool,
                        })
                        break

        return issues

    @staticmethod
    def _auto_fix(
        phases: list[dict[str, Any]],
        issues: list[dict[str, Any]],
        known: set[str],
    ) -> tuple[list[dict[str, Any]], set[str]]:
        """Attempt programmatic fixes. Returns (phases, set-of-fixed-ids)."""
        fixed: set[str] = set()

        for issue in issues:
            # Global issues (e.g. missing_artifact_tool) have no pi/si/ai
            if "pi" not in issue:
                continue
            pi, si, ai = issue["pi"], issue["si"], issue["ai"]
            action = phases[pi]["steps"][si]["actions"][ai]

            if issue["type"] == "unknown_tool":
                # High cutoff: only auto-fix obvious typos (e.g. "write_flie"
                # → 0.92 match).  Semantic mismatches like "rename_file"
                # → "move_file" (0.77) or "read_file" (0.85) go to the LLM
                # layer which understands intent, not just character overlap.
                matches = get_close_matches(
                    issue["tool"], list(known), n=1, cutoff=0.88)
                if matches:
                    old = action["tool"]
                    action["tool"] = matches[0]
                    logger.info("Auto-fix tool: %s -> %s (action %s)",
                                old, matches[0], issue["action_id"])
                    fixed.add(issue["id"])

            elif issue["type"] == "url_text":
                args = action.get("args") or {}
                key = issue["key"]
                ref = issue["ref"]
                if key in args and isinstance(args[key], str):
                    old = "{{output:" + ref + "}}"
                    new = "{{output:" + ref + ":url}}"
                    args[key] = args[key].replace(old, new)
                    logger.info("Auto-fix ref: %s -> %s (action %s.%s)",
                                old, new, issue["action_id"], key)
                    fixed.add(issue["id"])

            elif issue["type"] == "browser_via_process":
                # Replace os.start_process(chrome, [url]) with browser.open_url
                old_args = action.get("args") or {}
                proc_args = old_args.get("args", [])
                url = None
                for a in (proc_args if isinstance(proc_args, list) else []):
                    if isinstance(a, str) and a.startswith("http"):
                        url = a
                        break
                if not url:
                    exe = str(old_args.get("executable", ""))
                    if exe.startswith("http"):
                        url = exe
                if url:
                    action["tool"] = "browser.open_url"
                    action["args"] = {"url": url}
                    logger.info("Auto-fix: start_process→browser.open_url "
                                "(action %s, url=%s)", issue["action_id"], url)
                    fixed.add(issue["id"])

            elif issue["type"] == "bad_path_char":
                # Fix comma-for-slash typo in path (e.g. "C:/Users,explo" → "C:/Users/explo")
                a = action.get("args") or {}
                key = issue["key"]
                if key in a and isinstance(a[key], str):
                    old_val = a[key]
                    a[key] = old_val.replace(",", "/")
                    logger.info("Auto-fix path: comma→slash (action %s.%s)",
                                issue["action_id"], key)
                    fixed.add(issue["id"])

            elif issue["type"] == "create_missing_path":
                # create_docx/xlsx/pptx without path — remove the action
                logger.info("Auto-fix: removing pathless %s at %s",
                            action.get("tool", ""), issue["action_id"])
                fixed.add(issue["id"])

            elif issue["type"] == "duplicate_create":
                # Duplicate create_* for same path — remove the later one
                logger.info("Auto-fix: removing duplicate %s at %s",
                            action.get("tool", ""), issue["action_id"])
                fixed.add(issue["id"])

            elif issue["type"] == "missing_create_before_convert":
                # The plan has a *_to_pdf but no prior create_* for the source.
                # Cannot be auto-fixed (needs LLM to generate content).
                # Arg name normalization is handled by tools._smart_map at
                # call time, so no manual remapping needed here.
                pass

            elif issue["type"] == "write_file_for_office":
                # fs.write_file targeting .docx/.xlsx/.pptx →
                # replace tool name with office.create_* and remap args.
                old_tool = action["tool"]
                new_tool = issue["expected_tool"]
                a = action.get("args") or {}
                fpath = a.get("path", "")
                content_raw = a.get("content", "")
                action["tool"] = new_tool
                if new_tool == "office.create_docx":
                    # Preserve content as simple body text
                    action["args"] = {"path": fpath, "body": str(content_raw)}
                elif new_tool == "office.create_xlsx":
                    action["args"] = {"path": fpath}
                elif new_tool == "office.create_pptx":
                    action["args"] = {"path": fpath}
                logger.info("Auto-fix: %s→%s (action %s)",
                            old_tool, new_tool, issue["action_id"])
                fixed.add(issue["id"])

        # Remove duplicate actions and duplicate create_* (iterate in reverse)
        dup_indices: list[tuple[int, int, int]] = sorted(
            [(i["pi"], i["si"], i["ai"]) for i in issues
             if i["type"] in ("duplicate_action", "duplicate_create", "create_missing_path")],
            reverse=True,
        )
        for pi_d, si_d, ai_d in dup_indices:
            acts = phases[pi_d]["steps"][si_d]["actions"]
            if ai_d < len(acts):
                acts.pop(ai_d)
                logger.info("Auto-fix: removed action at %d.%d.%d",
                            pi_d + 1, si_d + 1, ai_d + 1)
                # Mark matching issues as fixed
                for iss in issues:
                    if iss.get("pi") == pi_d and iss.get("si") == si_d and iss.get("ai") == ai_d:
                        fixed.add(iss["id"])

        return phases, fixed

    async def _llm_fix(
        self,
        phases: list[dict[str, Any]],
        issues: list[dict[str, Any]],
        known: set[str],
        *,
        task_spec: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Use short-context LLM dialogue to fix remaining issues.

        Strategy: one focused call per issue, minimal context — just the
        broken action + issue description + tool list.  This avoids
        re-generating the entire plan and keeps the context window small.
        """
        tool_list_str = ", ".join(sorted(known))
        original_instruction = ""
        if task_spec:
            original_instruction = (
                task_spec.get("original_instruction", "")
                or task_spec.get("goal", ""))

        # ── Handle global issues (no pi/si/ai) first ──────────────
        artifact_issues = [i for i in issues
                           if i["type"] == "missing_artifact_tool"]
        per_action_issues = [i for i in issues
                             if i["type"] != "missing_artifact_tool"]

        if artifact_issues and original_instruction:
            # The plan is missing a required office.create_* tool.
            # Ask the LLM to regenerate JUST the action(s) that create
            # the missing artifact, then splice them into the plan.
            for ai_issue in artifact_issues:
                required = ai_issue["required_tool"]
                art_path = ai_issue["artifact_path"]
                prompt = (
                    f"The plan is missing a {required} action to create "
                    f"'{art_path}'.  Generate ONLY the single action JSON "
                    f"(with tool, args, desc) for {required}.\n"
                    f"The tool signature: {required}(path, "
                    f"{'content (list of block dicts)' if 'docx' in required else 'slides (list of slide dicts)' if 'pptx' in required else 'sheets (list of sheet dicts)'})\n"
                    f"Original task: {original_instruction}\n"
                    f"Return ONLY valid JSON.\n"
                )
                try:
                    msgs = [{"role": "user", "content": prompt}]
                    raw = await self.ollama.chat(
                        msgs, temperature=0.2, num_predict=2048, num_ctx=4096)
                    fixed = json.loads(extract_json(raw))
                    if isinstance(fixed, dict) and "tool" in fixed:
                        # Find the first office-related action in the plan
                        # and replace it, or prepend to first step.
                        replaced = False
                        _OFFICE_TOOLS = {
                            "office.create_docx", "office.create_xlsx",
                            "office.create_pptx", "office.docx_to_pdf",
                            "office.xlsx_to_pdf", "office.pptx_to_pdf",
                        }
                        for pi2, phase2 in enumerate(phases):
                            if replaced:
                                break
                            for si2, step2 in enumerate(phase2.get("steps", [])):
                                if replaced:
                                    break
                                for ai2, act2 in enumerate(step2.get("actions", [])):
                                    if act2.get("tool", "") in _OFFICE_TOOLS:
                                        step2["actions"][ai2] = fixed
                                        replaced = True
                                        logger.info(
                                            "LLM-fix artifact: replaced %s at "
                                            "%d.%d.%d with %s",
                                            act2.get("tool"), pi2+1, si2+1,
                                            ai2+1, fixed.get("tool"))
                                        break
                        if not replaced and phases and phases[0].get("steps"):
                            phases[0]["steps"][0].setdefault("actions", []).insert(0, fixed)
                            logger.info("LLM-fix artifact: prepended %s",
                                        fixed.get("tool"))
                except Exception as exc:
                    logger.warning("LLM artifact fix failed for %s: %s",
                                   ai_issue.get("required_tool"), exc)

        # ── Handle per-action issues ──────────────────────────────
        for issue in per_action_issues:
            pi, si, ai = issue["pi"], issue["si"], issue["ai"]
            action = phases[pi]["steps"][si]["actions"][ai]

            desc_parts: list[str] = []
            if issue["type"] == "unknown_tool":
                desc_parts.append(
                    f"Tool '{issue['tool']}' does not exist.")
            elif issue["type"] == "bad_ref":
                desc_parts.append(
                    f"Template {{{{output:{issue['ref']}}}}} in arg "
                    f"'{issue['key']}' references a non-existent action.")
            elif issue["type"] == "url_text":
                desc_parts.append(
                    f"Arg '{issue['key']}' uses {{{{output:{issue['ref']}}}}} "
                    f"from web.research (which returns TEXT, not a URL). "
                    f"Use {{{{output:{issue['ref']}:url}}}} for the URL, "
                    f"or switch to web.search if you need a URL as the "
                    f"primary output.")
            elif issue["type"] == "browser_via_process":
                desc_parts.append(
                    "os.start_process MUST NOT be used to launch a browser "
                    "or open a website. Use browser.open_url(url=...) instead. "
                    "browser.open_url automatically opens a new tab in the "
                    "existing browser. Replace this action entirely.")
            elif issue["type"] == "bad_template_expr":
                desc_parts.append(
                    f"Arg '{issue['key']}' contains an invalid template expression "
                    f"like {{{{$prev.replace(...)}}}}. Templates only support "
                    f"{{{{prev}}}} and {{{{output:N.M.K}}}} — no method calls. "
                    f"For text replacement, use shell.run_command with PowerShell: "
                    f"(Get-Content 'path') -replace 'old','new' | Set-Content 'path'. "
                    f"Or read with fs.read_file and replace in a separate step.")
            elif issue["type"] == "bad_path_char":
                desc_parts.append(
                    f"Arg '{issue['key']}' has a comma in the file path. "
                    f"Fix: replace comma with forward slash /.")
            elif issue["type"] == "missing_create_before_convert":
                src_path = issue.get("source_path", "")
                expected = issue.get("expected_create", "office.create_docx")
                desc_parts.append(
                    f"This action uses {issue['tool']} to convert "
                    f"'{src_path}', but no prior action creates that file. "
                    f"You MUST first use {expected} to create the source file "
                    f"before converting it. Return a JSON array of TWO actions: "
                    f"[{{create action with full content}}, {{convert action}}].")
            else:
                desc_parts.append(json.dumps(issue, ensure_ascii=False))

            is_multi_action = issue.get("type") == "missing_create_before_convert"

            # For missing_create_before_convert, include the original user
            # instruction so the LLM knows what content to generate.
            task_ctx = ""
            if is_multi_action and original_instruction:
                task_ctx = f"\nOriginal task: {original_instruction}\n"

            prompt = (
                "Fix this action. Return ONLY the corrected action JSON "
                "(with tool, args, desc).\n\n"
                f"Action: {json.dumps(action, ensure_ascii=False)}\n"
                f"Issue: {' '.join(desc_parts)}\n"
                f"Available tools: {tool_list_str}\n"
                f"{task_ctx}"
            )

            try:
                messages = [{"role": "user", "content": prompt}]
                raw = await self.ollama.chat(
                    messages, temperature=0.1, num_predict=2048, num_ctx=4096)
                fixed = json.loads(extract_json(raw))
                if is_multi_action and isinstance(fixed, list):
                    valid = [a for a in fixed
                             if isinstance(a, dict) and "tool" in a]
                    if valid:
                        actions_list = phases[pi]["steps"][si]["actions"]
                        actions_list[ai:ai+1] = valid
                        logger.info("LLM-fixed action %s: replaced 1 -> %d actions",
                                    issue["action_id"], len(valid))
                elif is_multi_action and isinstance(fixed, dict) and "tool" in fixed:
                    # LLM returned a single action (the create) — keep
                    # the original convert action after it.
                    actions_list = phases[pi]["steps"][si]["actions"]
                    actions_list.insert(ai, fixed)
                    logger.info("LLM-fixed action %s: inserted create before convert",
                                issue["action_id"])
                elif isinstance(fixed, dict) and "tool" in fixed:
                    phases[pi]["steps"][si]["actions"][ai] = fixed
                    logger.info("LLM-fixed action %s: %s -> %s",
                                issue["action_id"],
                                issue.get("tool", "?"),
                                fixed.get("tool", "?"))
            except Exception as exc:
                logger.warning("LLM fix failed for %s: %s",
                               issue["action_id"], exc)

        return phases

    async def diagnose(self, action: dict, trace: list[str], screenshot_b64: str = "") -> dict[str, Any]:
        """Diagnose why an action failed."""
        prompt = (
            "一个自动化动作执行失败，分析原因并给出修复建议。\n"
            f"动作: {json.dumps(action, ensure_ascii=False)}\n"
            f"执行轨迹: {'; '.join(trace[-5:])}\n"
        )
        if screenshot_b64:
            raw = await self.ollama.chat_with_image(prompt, screenshot_b64, schema=DIAGNOSIS_SCHEMA)
        else:
            messages = [{"role": "user", "content": prompt}]
            raw = await self.ollama.chat(messages, schema=DIAGNOSIS_SCHEMA, temperature=0.1)
        try:
            return json.loads(extract_json(raw))
        except (json.JSONDecodeError, TypeError):
            return {"diagnosis": "parse failed", "suggestion": "retry", "should_replan": False}

    async def replan(self, instruction: str, completed: list[dict], failed: dict | None,
                     observation: str) -> list[dict[str, Any]]:
        """Generate new plan phases for remaining work after failure."""
        prompt = (
            "前序步骤已部分完成或失败，基于当前状态规划剩余步骤。\n"
            f"原始指令: {instruction}\n"
            f"已完成: {json.dumps(completed, ensure_ascii=False)}\n"
            f"失败: {json.dumps(failed, ensure_ascii=False) if failed else '无'}\n"
            f"观察: {observation}\n"
            f"可用工具:\n{SKILL_LIST}\n"
        )
        messages = [{"role": "user", "content": prompt}]
        raw = await self.ollama.chat(messages, schema=PLAN_SCHEMA, temperature=0.3)
        return self._parse_plan(raw)

    @staticmethod
    def _parse_plan(raw: str) -> list[dict[str, Any]]:
        """Parse plan JSON, returning list of phase dicts."""
        try:
            cleaned = extract_json(raw)
            result = json.loads(cleaned)
        except (json.JSONDecodeError, TypeError):
            logger.warning("Failed to parse plan: %s", raw[:400])
            return []

        if isinstance(result, dict):
            phases = result.get("phases")
            if isinstance(phases, list):
                return phases
            # Fallback: maybe old flat format, wrap it
            nodes = result.get("nodes") or result.get("steps")
            if isinstance(nodes, list):
                return [{"title": "Execution", "steps": [
                    {"title": n.get("description", ""), "actions": [
                        {"tool": n.get("skill", n.get("tool", "")),
                         "args": n.get("inputs", n.get("args", {})),
                         "desc": n.get("description", "")}
                    ]} for n in nodes
                ]}]
        if isinstance(result, list):
            return result

        logger.warning("Unexpected plan format: %s", raw[:300])
        return []
