# 人间食事

家庭饮食管理与膳食规划项目。用户可以维护家庭成员档案、记录饮食、查看营养摄入，并通过对话生成多日菜单、采购清单和食材用量。系统支持照片辅助记录、菜谱检索、局部换菜、周营养图表与日历视图。

线上演示：[https://123.57.40.246/](https://123.57.40.246/)

公开源码以服务器当前后端发布 `20261209-evidence-query-experiment` 和线上前端发布 `20261112-plan-calendar-v1` 为准。本地未部署的实验脚本和食品数据提交材料不属于此代码快照。

## 项目特点

- 以家庭成员和饮食要求为上下文，生成菜单并按食材、价格和营养数据计算结果。
- 支持连续对话、澄清需求、局部替换菜品、保留菜单版本和导出。
- 提供账户、家庭档案、饮食记录、食物检索、照片营养估算及周历视图。
- 通过 FastAPI 提供服务端 API，通过 React 和 TypeScript 构建网页。
- 使用 SQLite 保存服务端账户及应用数据，使用独立数据目录保存部署状态。
- 菜单规划由应用流程编排，模型承担语言理解和内容生成，程序执行数量、成本及结构校验。

项目用于课程演示和研究开发。营养估算不能替代专业医疗或营养建议。公开源码快照不包含生产食品数据库、来源数据包、用户数据库或服务器密钥，数据准备要求见 `data/README.md`。

## 技术栈

| 部分 | 技术 |
| --- | --- |
| 前端 | React、TypeScript、Vite |
| 后端 | Python、FastAPI、Uvicorn |
| 数据存储 | SQLite |
| 模型接口 | DeepSeek API，可通过环境变量配置 |
| 食品检索 | BM25、ONNX Runtime 向量检索 |
| 生产服务 | Nginx、systemd、Let's Encrypt TLS |

## 代码结构

```text
.
├── app.py                      # 兼容入口及应用启动
├── web_api/                    # FastAPI 应用、API 路由及数据库层
├── food_agent/                 # 对话、规划、食品检索和业务规则
│   ├── prompts/                # 模型任务提示词
│   ├── conversation.py         # 对话流程和状态编排
│   ├── planner.py              # 菜单规划
│   ├── food_database.py        # 食品及菜谱数据访问
│   └── plan_tools.py           # 计划校验、营养与采购计算
├── frontend/                   # React + TypeScript 网页
│   └── src/                    # 页面、组件、样式和 API 客户端
├── data/                       # 数据准备说明；生产食品数据不随源码公开
├── scripts/                    # 数据处理、索引构建及评测工具
├── deploy/                     # 生产部署模板、检查脚本和发布记录
├── tests/                      # 后端和应用流程测试
├── requirements-web.txt        # 后端直接依赖
└── README.md
```

### 主要模块

- `web_api/app.py` 组装 FastAPI 服务，`web_api/conversations.py` 和相关模块处理账户会话、规划、聊天及饮食记录 API。
- `food_agent/conversation.py` 管理需求理解、澄清、检索、生成、校验和提交菜单版本的对话流程。
- `food_agent/food_database.py`、`food_agent/food_enrichment.py` 和 `food_agent/recipe_discovery.py` 提供食品数据、信息补全和菜谱发现能力。
- `food_agent/plan_tools.py` 根据结构化菜品和食材数据重新计算营养、成本、用量与采购清单。
- `food_agent/knowledge.py` 与 `food_agent/retrieval.py` 实现本地资料检索及向量索引访问。
- `frontend/src/` 包含聊天、规划、食物照片记录、饮食日历和营养图表界面。
- `deploy/CURRENT_DEPLOYMENT.md` 记录服务器当前前后端发布和运行架构。其他发布记录说明对应版本的改动与验证范围。

## 本地运行

需要 Python 3.11 或更新版本、Node.js 20 或更新版本。模型相关功能需要 DeepSeek API Key。无密钥时可运行不依赖在线模型的基础页面和测试。

### 启动后端

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-web.txt
$env:DEEPSEEK_API_KEY = "your-api-key"
$env:DEEPSEEK_CHAT_MODEL = "deepseek-flash"
$env:DEEPSEEK_VISION_MODEL = "deepseek-flash"
$env:FOOD_AGENT_CATALOG_MODE = "demo"
python -m uvicorn web_api.app:create_app --factory --reload
```

公开仓库不含受来源许可限制的正式食品数据。`FOOD_AGENT_CATALOG_MODE=demo` 使用代码内置演示食品目录；正式模式需要先准备获得授权的数据并运行 `python scripts/import_data.py`。后端 API 文档由 FastAPI 提供，默认地址为 `http://127.0.0.1:8000/docs`。

### 启动前端

```powershell
cd frontend
npm ci
npm run dev
```

本地前端的 API 地址按 `frontend/vite.config.ts` 配置代理。生产静态文件使用 `npm run build` 生成到 `frontend/dist/`。

### 配置

复制 `.env.example` 作为环境变量参考。应用不会自动读取 `.env` 文件。请通过本地环境或服务器密钥文件提供密钥，切勿提交真实密钥、数据库或用户记录。

| 变量 | 用途 |
| --- | --- |
| `DEEPSEEK_API_KEY` | 文本模型 API Key |
| `DEEPSEEK_VISION_API_KEY` | 可选的视觉模型 API Key，未配置时按应用设置使用文本模型密钥 |
| `DEEPSEEK_BASE_URL` | 文本模型服务地址 |
| `DEEPSEEK_CHAT_MODEL` | 对话与规划模型名称 |
| `DEEPSEEK_VISION_MODEL` | 图片理解模型名称 |
| `FOOD_AGENT_DATA_DIR` | 运行数据目录，生产环境与代码目录分离 |
| `FOOD_AGENT_WEB_DATA` | Web API SQLite 数据目录 |

## 数据与隐私

公开源码快照不包含服务器正式食品数据库及其来源数据包。服务器 SQLite 账号和应用数据、模型密钥、备份及用户上传图片均独立存放，不在 GitHub 源码中。部署时不要将数据库、个人档案、凭据或本机验证输出加入公开仓库。

食品价格和营养信息具有来源及核验状态。模型生成结果仍需用户检查，健康相关内容不构成诊断或治疗意见。

## 测试与质量检查

```powershell
python -m unittest discover -s tests -v
python -m compileall -q app.py food_agent web_api scripts tests
```

检查公网部署：

```powershell
python deploy/check_web.py
```

浏览器端检查和真实模型评测会调用浏览器或外部模型服务，使用前查看对应脚本说明。测试通过只说明对应自动化范围通过，不等于营养数据或模型效果经过全面验证。

## 生产部署

生产环境通过 Nginx 提供 `frontend/dist/` 静态资源，并把 `/api/` 请求转发给仅监听回环地址的 FastAPI/Uvicorn 服务。`deploy/food-agent-web.service` 展示 systemd 配置，`deploy/nginx-web.conf` 展示 Nginx 和 TLS 配置，`deploy/backup_web.py` 用于 SQLite 一致性备份。服务器当前后端发布于 2026-12-09，前端静态页面最近发布于 2026-11-12。

当前部署状态见 [`deploy/CURRENT_DEPLOYMENT.md`](deploy/CURRENT_DEPLOYMENT.md)，历史部署架构见 [`deploy/WEB_PRODUCTION.md`](deploy/WEB_PRODUCTION.md)。每次后端发布使用独立版本目录，经检查后切换 `web-current`，运行状态数据与发布代码分离。TLS 私钥、API Key、数据库和备份不属于公开源码。

## 许可与数据来源

当前仓库未声明统一的软件开源许可证，克隆或复用前请联系项目维护者确认。正式食品数据使用的来源包含有单独授权要求的数据，本公开快照不包含该数据集。请勿从旧项目材料或其他仓库提交记录推断其允许公开或再分发。
