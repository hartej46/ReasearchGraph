# ResearchGraph

**An AI-powered visual research workspace with an evolving team of agents — built to run on a laptop CPU.**

ResearchGraph bridges the two biggest bottlenecks in technical and scientific work:

1. **The Organization Gap** — Linear browser tabs, PDFs, notebooks, and disconnected notes hide how papers, datasets, code, hypotheses, and results relate.
2. **The Execution Gap** — Researchers lose hours to dependency errors, environment setup, and broken scripts, and failed runs rarely leave behind reusable memory.

ResearchGraph unifies a spatial knowledge canvas, an 8-step ReAct agent harness with human-in-the-loop approval gates, persistent error-fix memory, and an in-page Python Sandbox IDE into a single workspace supporting the full loop:

```text
Collect ──▶ Organize ──▶ Understand ──▶ Experiment ──▶ Learn ──▶ Share
```

---

## System Architecture & Workflow

![ResearchGraph Multi-Agent & Sandbox Architecture](docs/researchgraph_architecture.png)

> Editable diagram source: [`docs/researchgraph_architecture.excalidraw`](docs/researchgraph_architecture.excalidraw)

```mermaid
flowchart LR
    A["Research Input\narXiv URL · PDF · What-If Prompt"] --> B["8-Step ReAct Harness\nReader · Clusterer · Experiment · Debugger"]
    T["Live Discovery Tools\narXiv · Hugging Face · GitHub · Web"] -.-> B
    B -->|"Typed $ref Actions"| C{"Human-in-the-Loop Gate\nApprove · Revise · Stop · Auto-Apply"}
    C --> D["CPU Sandbox IDE\nmain.py · deps check · upstream_context.json"]
    D -->|"Non-zero exit / Traceback"| E["Auto-Debug + Research Memory\nFix code/deps -> error_fix node"]
    E -->|"Re-run verified"| D
    D --> F["Verified Output\nReact Flow Graph · Result Nodes · Markdown & Snapshot"]
    E -.-> G[("PostgreSQL (10 Tables)\nnodes · edges · agents · agent_logs · research_memory")]
    F --> G
```

---

## Product Screenshots

| Workspace Graph & Assistant | In-Page CPU Sandbox IDE | Landing & Live Reproduction Flow |
| :---: | :---: | :---: |
| ![Workspace Graph & Research Assistant](docs/screenshots/ss1_alt.png) | ![In-Page Sandbox IDE](docs/screenshots/ss2_sandbox_ide.png) | ![Landing Hero & Reproduction Flow](docs/screenshots/ss3_landing.png) |

---

## Key Capabilities

### 1. Visual Research Workspace (`Graph`, `Topic`, `Grid` Views)
- **9 Typed Node Kinds:** `paper`, `question`, `dataset`, `code`, `experiment`, `result`, `error_fix`, `note`, `group`.
- **Semantic Edge Relationships:** `References`, `Extends research`, `Contradicts findings`, `Implements methodology`, `Reproduces results`, `Depends on experiment`, `Uses dataset`, `Produces output`, with AI-suggested edges (`pending` / `accepted` / `rejected`).
- **Context Propagation:** Connected upstream nodes (`paper`, `dataset`, `question`, `code`, `result`) automatically populate `upstream_context.json` inside downstream sandbox directories.
- **Navigation & Organization:** Live node search/jump-to-node, comments/highlights, custom tags, topic group clustering, and edge-aware DAG auto-layout.

### 2. Autonomous 8-Step ReAct Agent Harness
Inside [Backend/services/harness.py](Backend/services/harness.py), the Research Assistant plans multi-step research and engineering workflows using live discovery and execution tools:

- **Read / Discovery Tools (8):**
  `fetch_url`, `search_arxiv`, `search_huggingface`, `search_github`, `web_search`, `get_node_context`, `list_sandbox_files`, `read_sandbox_file`
- **Canvas & Sandbox Mutation Tools (11):**
  `create_node`, `update_node`, `connect_nodes`, `update_edge_review`, `delete_node`, `delete_edge`, `run_experiment`, `build_sandbox`, `write_sandbox_file`, `install_sandbox_deps`, `run_sandbox_script`
- **Symbolic `$ref` Chaining:** Nodes and sandboxes created within a single run reference one another via `"$paper_1"`, `"$sandbox_1"`, etc., wiring edges and upstream context automatically.

### 3. In-Page Python Sandbox IDE & Self-Healing Execution
- Opens directly over the canvas in a dismissible modal ([Frontend/src/components/SandboxIDE.jsx](Frontend/src/components/SandboxIDE.jsx)) backed by [Backend/services/paper_scaffold.py](Backend/services/paper_scaffold.py) and [Backend/services/project_sandbox.py](Backend/services/project_sandbox.py).
- Includes multi-file tree (`main.py`, `config.py`, `model.py`, `requirements.txt`, `README.md`, `upstream_context.json`), dependency inspection/install, isolated CPU subprocess execution, AI code tweak proposals, and auto-debug repair loops that record verified fixes to `research_memory` and `error_fix` nodes.

### 4. Evolving Team of Agents & Human-in-the-Loop Control
- **Default Specialist Roster:** `Reader Agent`, `Clusterer Agent`, `Experiment Agent`, `Debugger Agent`, and `Harness Agent` (plus dynamic specialist creation via `POST /agents`).
- **Quality Feedback & Auto-Retirement:** Inline 👍 / 👎 ratings in the assistant sidebar update `rating_score` (`POST /agents/{id}/rate`); specialists dropping below `0.6` automatically retire.
- **Control Anytime:** Toggle `Auto-apply changes`, review individual or bulk proposals (`Approve`, `Approve All`, `Reject`, `Redirect`), `Stop` in-flight agent runs via `AbortController`, pause/resume/mute specialists in the **Research Team** modal, or dictate prompts via browser `SpeechRecognition`.

### 5. Collaboration, Remote Monitoring & Export
- **Workspaces & Auth:** JWT + session authentication (`signup`, `login`, one-click `demo`), multi-workspace management, and collaborator invitations (`viewer` / `editor`).
- **Shareable Frozen Snapshots:** Generate public snapshot links (`POST /workspaces/{id}/share`) with one-click private fork continuation (`POST /share/{token}/continue`).
- **Responsive Mobile Switcher & Offline Queue:** Narrow viewport (`<= 860px`) `Canvas | Assistant` toggle, offline mutation queue, evolution timeline replay, and full **Markdown export** (`GET /workspaces/{id}/export`).

---

## How ResearchGraph Differs

| Capability | Zotero / Browser Tabs | Obsidian / Notion | Jupyter / Colab | Standard AI Chat | **ResearchGraph** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Spatial Knowledge Map** | Linear lists | Markdown notes only | Sequential cells | Scrollback log | Typed nodes & semantic links |
| **Laptop-CPU Execution & Auto-Fix** | No | No | Manual debugging | Unverified snippets | Live sandbox + dependency & data auto-fix |
| **Persistent Error Memory** | No | Manual wiki | Lost on restart | Session-scoped | Linked `error_fix` memory nodes |
| **Evolving Agent Team** | No | Single prompt | No | Stateless bot | Controller routing + inline quality feedback |
| **Human-in-the-Loop Control** | Manual | Manual | Manual | Auto-overwrites | `Approve`, `Dismiss`, `Revise`, or `Stop` anytime |

---

## Architecture & Repository Layout

```text
ReasearchGraph/
├── Backend/
│   ├── main.py                        # FastAPI entrypoint, CORS, routers & WebSocket /ws/{workspace_id}
│   ├── requirements.txt               # FastAPI, Uvicorn, psycopg2, PyJWT, httpx, beautifulsoup4, pypdf, etc.
│   ├── Database/
│   │   ├── schema.sql                 # PostgreSQL schema (10 tables) + default agent seed data
│   │   └── init_db.py                 # Standalone DB initializer delegating to core.db.init_db()
│   ├── core/
│   │   ├── db.py                      # PostgreSQL connection pool helper, init_db(), demo workspace seeding
│   │   ├── llm.py                     # Unified LLM wrapper (Gemini, OpenAI, Anthropic, Ollama)
│   │   └── ws.py                      # WebSocket broadcast manager for live agent cursors & graph updates
│   ├── controllers/                   # Auth, graph, and agent request controllers
│   ├── models/schemas.py              # Pydantic request/response models
│   ├── routes/
│   │   ├── auth_routes.py             # /auth/signup, /login, /demo, /logout, /me
│   │   ├── graph_routes.py            # Workspaces, nodes, edges, share snapshots, collaborators, timeline, export
│   │   └── agent_routes.py            # Harness, agents, ratings, pause/resume, logs, memory, what-if, fetch/pdf tools
│   ├── routers/
│   │   └── sandbox_routes.py          # /sandbox/scaffold, /autopilot, /install, /state, /file, /tasks, /run, /tweak
│   └── services/
│       ├── harness.py                 # 8-step ReAct loop, 19 read/mutation tools & $ref resolution
│       ├── tools.py                   # arXiv, Hugging Face Hub, GitHub, webpage & PDF text extraction
│       ├── paper_scaffold.py          # Multi-file paper-to-CPU-Python project generator & verifier
│       ├── project_sandbox.py         # Isolated workspace file tree, dependency check & script execution
│       ├── sandbox.py                 # General experiment execution, auto-debug & research_memory logging
│       ├── agents.py                  # Reader, Clusterer, Experiment, Debugger & What-If agents
│       └── controller.py              # Specialist agent creation, activation & score-based routing
├── Frontend/
│   ├── package.json                   # React 19, Vite, @xyflow/react, Lucide icons, react-router-dom
│   └── src/
│       ├── pages/
│       │   ├── LandingPage.jsx        # Product overview, interactive previews & system comparison
│       │   ├── DashboardPage.jsx      # Multi-workspace manager & demo launcher
│       │   ├── WorkspaceCanvas.jsx    # Interactive graph, voice/mobile controls, chat & Research Team modal
│       │   ├── SharedWorkspacePage.jsx# Frozen snapshot viewer + private fork continuation
│       │   ├── LoginPage.jsx          # Sign in + Demo workspace entry
│       │   └── SignupPage.jsx         # Account registration
│       └── components/
│           ├── ResearchNode.jsx       # Typed node card renderer with contextual actions
│           ├── SandboxIDE.jsx         # In-page popup Python IDE with AI code assistant & terminal
│           ├── ActionModal.jsx        # Quick-add modal (Paper URL, PDF upload, Question, Dataset, Code)
│           ├── EngineModal.jsx        # BYO LLM configuration (Gemini, OpenAI, Anthropic, local/tunneled Ollama)
│           └── FluidBackground.jsx    # Interactive canvas background for landing/auth views
└── docs/
    ├── researchgraph_architecture.excalidraw  # Editable Excalidraw architecture diagram
    ├── researchgraph_architecture.png         # Rendered architecture diagram
    └── screenshots/                           # Live UI captures (Workspace, Sandbox IDE, Landing)
```

---

## Database Schema (PostgreSQL — 10 Tables)

Defined in [`Backend/Database/schema.sql`](Backend/Database/schema.sql) and automatically bootstrapped via [`Backend/core/db.py`](Backend/core/db.py):

| Table | Purpose |
| :--- | :--- |
| `users` | Researcher accounts (`id`, `name`, `email`, `password_hash`) |
| `sessions` | JWT / session tracking (`token`, `user_id`, `expires_at`) |
| `workspaces` | Independent workspaces owned by researchers (`id`, `name`, `description`, `user_id`) |
| `nodes` | Typed graph objects (`paper`, `question`, `dataset`, `code`, `experiment`, `result`, `error_fix`, `note`, `group`) + JSON metadata/tags & canvas coordinates |
| `edges` | Directed semantic links with AI suggestion tracking (`is_ai_suggested`, `status`: `pending \| accepted \| rejected`) |
| `agents` | Specialist roster (`status`, `rating_score`, `tasks_completed`, `is_active`) |
| `agent_logs` | Conversational history, tool actions, serialized `payload_json`, and HITL `approval_status` |
| `research_memory` | Persistent `success` / `failure` / `fix` signatures tied to experiment nodes |
| `workspace_shares` | Public snapshot tokens with frozen JSON payloads and `shared_by_name` |
| `workspace_collaborators` | Per-workspace collaborator emails and roles (`viewer` / `editor`) |

---

## Core API Endpoints

| Group | Endpoints |
| :--- | :--- |
| **Auth (`/auth`)** | `POST /auth/signup`, `POST /auth/login`, `POST /auth/demo`, `POST /auth/logout`, `GET /auth/me` |
| **Graph & Workspaces** | `GET/POST /workspaces`, `DELETE /workspaces/{id}`, `GET /workspaces/{id}/graph`, `POST /nodes`, `PATCH /nodes/{id}`, `PATCH /nodes/{id}/position`, `DELETE /nodes/{id}`, `POST /edges`, `DELETE /edges/{id}`, `POST /workspaces/{id}/edges/review`, `POST /workspaces/{id}/nodes/{node_id}/auto-connect`, `GET /workspaces/{id}/timeline`, `GET /workspaces/{id}/export` |
| **Sharing & Collaborators** | `POST /workspaces/{id}/share`, `GET /share/{token}`, `POST /share/{token}/continue`, `POST /share/{token}/join`, `GET/POST /workspaces/{id}/collaborators` |
| **Agents & Harness** | `POST /workspaces/{id}/agents/harness`, `POST /workspaces/{id}/agents/dispatch`, `POST /workspaces/{id}/agents/analyze`, `POST /workspaces/{id}/agents/what-if`, `POST /workspaces/{id}/agents/suggest-next`, `GET /workspaces/{id}/logs`, `POST /logs/{id}/decision`, `POST /workspaces/{id}/logs/approve-all`, `GET /workspaces/{id}/memory` |
| **Team Management** | `GET/POST /agents`, `PATCH /agents/{id}/retire`, `PATCH /agents/{id}/reactivate`, `POST /agents/{id}/rate`, `POST /agents/{id}/pause`, `POST /agents/{id}/resume` |
| **Sandbox IDE (`/sandbox`)** | `POST /sandbox/scaffold`, `POST /sandbox/autopilot`, `POST /sandbox/install`, `GET /sandbox/state`, `GET/PUT /sandbox/file`, `PATCH /sandbox/tasks/{id}`, `POST /sandbox/run`, `POST /sandbox/tweak` |
| **Tools & WebSocket** | `POST /tools/fetch-url`, `POST /tools/upload-pdf`, `POST /llm/test`, `WS /ws/{workspace_id}` |

---

## Local Setup (Laptop CPU)

### Prerequisites
- **Python** `3.10+`
- **PostgreSQL** (`14+` recommended)
- **Node.js** `18+` and `npm`

### 1. Configure & Start the Backend (`:8000`)

Create `Backend/.env` with your PostgreSQL connection string and optional LLM keys (LLM keys can also be added directly from the in-app **Engine** modal):

```env
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/researchgraph
GEMINI_API_KEY=your_gemini_api_key_here
```

Install dependencies, initialize the database, and start FastAPI:

```bash
cd Backend
pip install -r requirements.txt
python Database/init_db.py
uvicorn main:app --reload --port 8000
```

### 2. Start the Frontend (`:5173`)

```bash
cd Frontend
npm install
npm run dev
```

Open `http://localhost:5173` in Chrome, Safari, or Edge. Click **Launch Live Demo** to jump directly into the pre-seeded SMOTE reproducibility workspace, or sign up to start from an arXiv paper, uploaded PDF, or research question.

---

## Example Workflow

1. **Collect:** Paste an arXiv URL, upload a PDF, or ask the Research Assistant: *"Find Attention Is All You Need papers, Hugging Face datasets, and GitHub repos, then link them."*
2. **Organize:** Inspect the AI's expandable action summary and click **Approve All** (or enable **Auto-apply changes**) to wire typed nodes and semantic edges on the canvas.
3. **Understand & Experiment:** Click **Reproduce** or **</> Open IDE** on any `Paper` / `Code` node to scaffold and run a CPU-safe Python reproduction inside the in-page **Sandbox IDE**.
4. **Learn ("What If"):** Ask *"What if we replace Decision Tree with a balanced Random Forest?"* to branch the experiment, inspect comparative metrics, and log any auto-repaired failure in `research_memory`.
5. **Share & Export:** Open `••• -> Share Snapshot` to generate a read-only link anyone can fork privately, or `••• -> Export Markdown` for a clean research report.

---

## Team (`forumula4`)
- **Parth Bhoir** *(Team Leader)*
- **Jay Patil**
- **Hartejsingh Sandhu**
- **Aarya Raut**
