# LocalVision Task Agent

Windows 桌面任务自动化系统。通过 LLM 规划 + 程序化工具执行，完成文件操作、Office 文档生成、网页搜索与抓取、进程管理、键盘交互等任务。

## 架构

```
用户指令 → 归一化器(LLM) → 任务规划器(LLM) → 执行器 → 工具调用
                                    ↓
                              三层计划结构
                          Phase → Step → Action
```

- **LLM**: Ollama qwen3:8b（本地运行，支持思考模式）
- **工具调度**: 43 个注册工具，通过 `inspect.signature` 智能参数映射
- **计划验证**: 自动检测 + 自动修复 + LLM 修复的多轮校验

## 快速开始

### 前置要求

| 组件 | 版本 | 安装 |
|------|------|------|
| Python | >= 3.11 | [python.org](https://www.python.org/downloads/) |
| Ollama | latest | [ollama.com](https://ollama.com/) |
| qwen3:8b | - | `ollama pull qwen3:8b` |

### 一键启动

```powershell
# PowerShell（推荐）
powershell -ExecutionPolicy Bypass -File start.ps1
```

启动脚本会自动：
1. 检查 Python 环境
2. 安装依赖（首次运行）
3. 启动 Ollama 服务（如未运行）
4. 拉取 LLM 模型（如未下载）
5. 启动交互式 TUI

### 手动启动

```powershell
# 安装依赖（两种方式任选其一）
pip install -r requirements.txt
# 或
pip install -e .

# 安装 Playwright 浏览器
python -m playwright install chromium

# 启动 Ollama（另一个终端）
ollama serve

# 启动 TUI
cd f:\local-gui
python -m tui
```

### 启动 API 服务（可选）

```powershell
uvicorn src.main:app --host 0.0.0.0 --port 8000
```

## TUI 使用

```
/auto <任务描述>    自动规划并执行
/plan <任务描述>    仅生成计划，手动确认后执行
/help               查看所有命令
Tab                 自动补全
Alt+Enter           多行输入
Ctrl+C              取消当前操作
```

示例：

```
/auto 创建一个Excel，包含姓名、年龄、城市三列，5行数据，保存到桌面 test.xlsx
/auto 搜索GitHub上star最多的Python项目，把前10个写入桌面 top_repos.txt
/auto 把桌面的 report.docx 转换成 PDF
```

## 工具集

### 文件系统 (7)
| 工具 | 功能 |
|------|------|
| `fs.write_file` | 写文件（自动创建目录） |
| `fs.read_file` | 读文件 |
| `fs.ensure_dir` | 创建目录 |
| `fs.list_dir` | 列出目录 |
| `fs.file_exists` | 检查存在 |
| `fs.move_file` | 移动/重命名 |
| `fs.copy_file` | 复制文件 |

### 系统与进程 (4)
| 工具 | 功能 |
|------|------|
| `shell.run_command` | 执行 PowerShell 命令（支持 working_directory, timeout） |
| `shell.get_env` | 读取环境变量 |
| `os.start_process` | 启动进程（支持 URI 协议） |
| `os.open_with_default` | 用默认程序打开 |

### Office 文档 (9)
| 工具 | 功能 |
|------|------|
| `office.create_docx` | 创建 Word（标题/段落/表格/列表/图片） |
| `office.create_xlsx` | 创建 Excel（公式/样式/图表/筛选/条件格式） |
| `office.create_pptx` | 创建 PPT（文本框/形状/图表/图片） |
| `office.read_docx` | 读取 Word 内容 |
| `office.read_xlsx` | 读取 Excel 内容 |
| `office.modify_xlsx` | 修改 Excel（设值/公式/插删行列/样式/图表） |
| `office.docx_to_pdf` | Word 转 PDF |
| `office.xlsx_to_pdf` | Excel 转 PDF |
| `office.pptx_to_pdf` | PPT 转 PDF |

### 网页与搜索 (9)
| 工具 | 功能 |
|------|------|
| `web.research` | 多步互联网研究（LLM 驱动） |
| `web.search` | 搜索引擎查询 |
| `web.fetch_content` | 抓取网页正文 |
| `web.find_in_page` | 网页内关键词搜索 |
| `web.screenshot` | 网页截图 |
| `web.download_file` | 下载文件 |
| `web.download_image` | 下载图片 |
| `web.search_and_extract` | 搜索+抓取一步到位 |
| `web.batch_fetch` | 批量抓取多个 URL |

### 浏览器与交互 (3)
| 工具 | 功能 |
|------|------|
| `browser.open_url` | 在浏览器中打开 URL |
| `hotkey.send` | 发送键盘快捷键 |
| `clipboard.paste` | 通过剪贴板粘贴文本 |

### 窗口与屏幕 (5)
| 工具 | 功能 |
|------|------|
| `window.focus` | 聚焦窗口 |
| `window.list` | 列出可见窗口 |
| `window.foreground` | 获取前台窗口 |
| `screen.capture` | 截取屏幕 |
| `screen.info` | 屏幕分辨率/DPI |

## 配置

编辑 `config.yaml`：

```yaml
ollama:
  base_url: "http://localhost:11434"
  model: "qwen3:8b"
  timeout: 180
  keep_alive: "5m"

desktop_path: "C:/Users/你的用户名/Desktop"
```

也可通过环境变量覆盖：

```powershell
$env:OLLAMA_MODEL = "qwen3:14b"
$env:DESKTOP_PATH = "D:/MyDesktop"
```

### 敏感数据

⚠️ **重要**：`var/chrome-profile/` 目录包含浏览器运行时数据（浏览历史、Cookie、缓存等），已被 `.gitignore` 排除。请勿将此目录提交到版本控制系统。

## 项目结构

```
local-gui/
├── config.yaml          # 配置文件
├── pyproject.toml       # 项目依赖（pip install -e .）
├── requirements.txt     # 依赖清单（pip install -r requirements.txt）
├── .gitignore          # Git 忽略规则（排除 var/、__pycache__ 等）
├── start.ps1           # 一键启动脚本
├── src/
│   ├── main.py          # FastAPI 服务入口
│   ├── config.py        # 配置加载
│   ├── llm.py           # Ollama LLM 客户端（流式思考+循环检测）
│   ├── planner.py       # 任务规划器（归一化+三层计划+验证修复）
│   ├── executor.py      # 执行器（模板解析+工具分发+CDP同步）
│   ├── services.py      # 服务管理（Ollama 生命周期）
│   └── tools/
│       ├── __init__.py   # 工具注册中心 + 智能参数映射
│       ├── filesystem.py # 文件操作
│       ├── shell.py      # 命令执行 + 进程管理
│       ├── office.py     # Office 文档（Word/Excel/PPT）
│       ├── input.py      # 键盘/鼠标输入
│       ├── window.py     # 窗口管理
│       ├── screen.py     # 屏幕截图
│       └── web/          # 网页工具栈
│           ├── search.py     # SearXNG 搜索
│           ├── fetcher.py    # HTTP 抓取
│           ├── renderer.py   # Playwright 渲染
│           ├── extractor.py  # 内容提取
│           ├── researcher.py # 多步研究（ReAct）
│           └── ...
├── tui/
│   ├── __main__.py      # TUI 入口
│   ├── app.py           # 交互主循环
│   ├── input.py         # prompt_toolkit 输入
│   └── render.py        # Rich 渲染器
└── tests/
    ├── test_tools.py    # 工具单元测试
    └── test_tasks.py    # 任务集成测试
```

## API 端点

启动 API 服务后可用：

| 方法 | 路径 | 功能 |
|------|------|------|
| GET | `/health` | 健康检查 |
| GET | `/tools` | 列出工具 |
| POST | `/tools/call` | 调用工具 |
| POST | `/task` | 提交任务 |
| POST | `/task/normalize` | 归一化指令 |
| POST | `/task/plan` | 生成计划 |

## 技术特性

- **智能参数映射**：`inspect.signature` + 语义分组 + 模糊匹配，自动适配 LLM 输出的参数名
- **循环检测**：流式输出中实时检测思考/内容循环，防止 token 浪费
- **计划验证**：多轮检测（未知工具、错误引用、重复动作等）+ 自动修复 + LLM 修复
- **模板引用**：`{{prev}}`、`{{output:N.M.K}}`、`{{output:N.M.K:url}}` 跨步骤数据传递
- **颜色标准化**：Office 工具自动处理 `#RGB` → `FFRRGGBB` 格式转换
- **CDP 同步**：通过 Chrome DevTools Protocol 实时同步浏览器 URL
