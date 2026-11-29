# ResearchGraph

**An AI-powered visual research workspace with an evolving team of agents — built to run on a laptop CPU.**

ResearchGraph closes two gaps that fracture modern technical and scientific work:
1. **The Organization Gap** — Linear browser tabs, PDF folders, and notes hide how papers, datasets, code, hypotheses, and experiments relate.
2. **The Execution Gap** — Researchers lose hours to dependency errors, shape mismatches, and broken setup steps, and failed runs rarely leave behind reusable memory.

ResearchGraph unifies a spatial knowledge canvas, a conversational ReAct agent harness with human-in-the-loop controls, persistent research memory, and an in-browser Python Sandbox IDE into a single workspace supporting the full loop:

`Collect -> Organize -> Understand -> Experiment -> Learn -> Share`

---

## Key Capabilities

- **Visual Research Canvas (`Graph`, `Topic`, `Grid` modes):** Typed research nodes (`Paper`, `Reference`, `Hypothesis`, `Experiment`, `Code`, `Dataset`, `Result`, `Fix`, `Note`, `Cluster`) with semantic edge labels (`References`, `Extends research`, `Contradicts findings`, `Implements methodology`, `Reproduces results`, `Depends on experiment`, `Uses dataset`, `Produces output`), search jump-to-node, comments/highlights, tags, and edge-aware DAG auto-layout.
- **Conversational Agent Harness (`8-step ReAct`):** Natural-language Research Assistant sidebar backed by live tools (`fetch_url`, `search_arxiv`, `search_huggingface`, `search_github`, `web_search`, `get_node_context`, `list_sandbox_files`, `read_sandbox_file`, `create_node`, `connect_nodes`, `build_sandbox`, `write_sandbox_file`, `install_sandbox_deps`, `run_sandbox_script`, `run_experiment`). Nodes pass upstream artifacts (`upstream_context.json`) automatically to downstream code/experiment nodes.
- **Persistent In-Page Sandbox IDE:** Turns papers or questions into runnable CPU-safe Python projects with file tree, code editor, terminal output, AI auto-repair on failure, and verified metric extraction back onto the graph.
- **What-If Branching & Research Memory:** Fork any experiment with natural-language modifications, execute both variants on CPU, compare results side-by-side, and persist every error + verified fix (`error_fix`) in workspace memory so future runs avoid known pitfalls.
- **Human-in-the-Loop & Evolving Agent Team:** Review proposed changes (`Approve`, `Approve All`, `Dismiss`, `Revise`), stop active runs anytime, dictate prompts via voice (`SpeechRecognition`), rate specialist outputs inline (`👍 / 👎`, automatically retiring underperforming specialists below `0.6`), or pause/mute/spawn specialists from the **Research Team** drawer.
- **Mobile Monitoring, Offline Queue & Snapshots:** Responsive `< 860px` `Canvas | Assistant` switcher, offline mutation cache & sync queue, evolution timeline replay, Markdown export, and shareable frozen workspace snapshots with one-click private fork continuation.

---

## How ResearchGraph Differs

| Capability | Zotero / Browser Tabs | Obsidian / Notion | Jupyter / Colab | Standard AI Chat | **ResearchGraph** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Spatial Knowledge Map** | Linear lists | Markdown notes only | Sequential cells | Scrollback log | Typed nodes & semantic links |
| **Laptop-CPU Execution & Auto-Fix** | No | No | Manual debugging | Unverified code blocks | Live sandbox + dependency & data auto-fix |
| **Persistent Error Memory** | No | Manual wiki | Lost on kernel restart | Session-scoped | Linked `error_fix` memory nodes |
| **Evolving Agent Team** | No | Single prompt | No | Stateless assistant | Controller routing + inline quality feedback |
| **Human-in-the-Loop Control** | Manual | Manual | Manual | Auto-overwrites | `Approve`, `Dismiss`, `Revise`, or `Stop` anytime |

---

## Architecture

```text
Frontend/ (React 19 + Vite + @xyflow/react)
├── src/pages/LandingPage.jsx          # Product overview, live demos & system comparison
├── src/pages/DashboardPage.jsx        # Multi-workspace manager & demo launcher
├── src/pages/WorkspaceCanvas.jsx      # Interactive graph, inspector, voice/mobile controls, chat & Research Team modal
├── src/pages/SharedWorkspacePage.jsx  # Read-only snapshot viewer + Continue-to-fork
├── src/components/ResearchNode.jsx    # Typed node renderer with contextual actions
├── src/components/SandboxIDE.jsx      # In-page popup Python IDE with AI code tweak & terminal
└── src/components/EngineModal.jsx     # BYO API key config (Gemini, OpenAI, Anthropic)

Backend/ (FastAPI + PostgreSQL)
├── main.py                            # App entry & router wiring
├── routes/                            # auth_routes, graph_routes, agent_routes
├── controllers/                       # Request handling & approval gating
└── services/
    ├── harness.py                     # 8-step ReAct loop, tool dispatch & $ref node wiring
    ├── tools.py                       # arXiv, Hugging Face Hub, GitHub & webpage retrieval
    ├── paper_scaffold.py              # Paper-to-runnable CPU Python project generator
    ├── project_sandbox.py             # Workspace file tree & execution runtime
    ├── sandbox.py                     # CPU-safe reproduction & auto-debug loop
    ├── agents.py                      # Specialist agents, rating & auto-retirement (< 0.6)
    └── controller.py                  # Dynamic specialist routing
```

---

## Local Setup (Laptop CPU)

### Prerequisites
- Python `3.10+`
- PostgreSQL database
- Node.js `18+` and `npm`

### 1. Start the Backend (`:8000`)

```bash
cd Backend
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

> Environment variables (configure in `Backend/.env`): `DATABASE_URL` (PostgreSQL connection string) and `GEMINI_API_KEY` (can also be configured directly in the UI via the AI Engine dialog).

### 2. Start the Frontend (`:5173`)

```bash
cd Frontend
npm install
npm run dev
```

Open `http://localhost:5173` in Chrome, Safari, or Edge. Click **Try Demo Workspace** for an instant pre-seeded SMOTE reproducibility graph, or sign up and start from a paper URL or research question.

---

## Example Walkthrough

1. **Collect:** Open a workspace and paste an arXiv URL or ask the Research Assistant: *"Find papers and Hugging Face datasets for SMOTE vs class weights, and link them."*
2. **Organize:** Review or click **Approve All** to materialize typed nodes and semantic edges on the canvas.
3. **Understand & Experiment:** Select a `Paper` or `Code` node and open **Sandbox IDE** (in-page popup) or click **Run Reproduction** to execute a CPU-safe baseline and extract metrics.
4. **Learn ("What If"):** Ask *"What if we replace Decision Tree with Random Forest?"* to fork the experiment branch, run both, and record any error/fix memory automatically.
5. **Share & Export:** Click `••• -> Share Snapshot` to generate a read-only URL anyone can fork privately, or `••• -> Export Markdown` for a clean research document.
