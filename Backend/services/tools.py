import asyncio
import base64
import io
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus, urlparse

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

USER_AGENT = "ResearchGraph-Agent/1.0 (+https://github.com/yay1503/ReasearchGraph)"
DEFAULT_TIMEOUT = 15.0

ARXIV_ID_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf|html)/)?(\d{4}\.\d{4,5}(?:v\d+)?)",
    re.IGNORECASE,
)
GITHUB_REPO_RE = re.compile(
    r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)


def _clean_text(text: str, limit: int = 4000) -> str:
    collapsed = re.sub(r"\s+", " ", text or "").strip()
    if len(collapsed) > limit:
        return collapsed[:limit].rstrip() + "..."
    return collapsed


async def fetch_arxiv_paper(arxiv_id: str) -> dict:
    """Fetch paper metadata and abstract from arXiv Atom API with Hugging Face fallback."""
    clean_id = arxiv_id.removesuffix(".pdf")
    api_url = f"https://export.arxiv.org/api/query?id_list={quote_plus(clean_id)}"
    try:
        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True) as client:
            res = await client.get(api_url, headers={"User-Agent": USER_AGENT})
            res.raise_for_status()

        root = ET.fromstring(res.text)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        if entry is None:
            raise ValueError(f"No arXiv entry found for ID '{clean_id}'")

        title = _clean_text(entry.findtext("atom:title", default="", namespaces=ns), 300)
        summary = _clean_text(entry.findtext("atom:summary", default="", namespaces=ns), 4000)
        published = (entry.findtext("atom:published", default="", namespaces=ns) or "")[:10]
        authors = [
            a.findtext("atom:name", default="", namespaces=ns).strip()
            for a in entry.findall("atom:author", ns)
        ]
    except Exception:
        base_id = clean_id.split("v")[0]
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            hf_res = await client.get(
                f"https://huggingface.co/api/papers/{quote_plus(base_id)}",
                headers={"User-Agent": USER_AGENT},
            )
            hf_res.raise_for_status()
            hf_data = hf_res.json()
        title = _clean_text(hf_data.get("title") or f"arXiv:{clean_id}", 300)
        summary = _clean_text(hf_data.get("summary") or "", 4000)
        published = str(hf_data.get("publishedAt") or "")[:10]
        authors = [
            str(a.get("name") or "").strip()
            for a in (hf_data.get("authors") or [])
            if isinstance(a, dict) and a.get("name")
        ]

    abs_url = f"https://arxiv.org/abs/{clean_id}"
    content_parts = []
    if authors:
        content_parts.append(f"Authors: {', '.join(authors[:6])}")
    if published:
        content_parts.append(f"Published: {published}")
    if summary:
        content_parts.append(f"Abstract: {summary}")

    return {
        "source_type": "arxiv",
        "url": abs_url,
        "title": title or f"arXiv:{clean_id}",
        "content": "\n".join(content_parts),
        "metadata": {
            "arxiv_id": clean_id,
            "authors": authors[:10],
            "published": published,
            "pdf_url": f"https://arxiv.org/pdf/{clean_id}.pdf",
        },
    }


async def fetch_github_repo(owner: str, repo: str) -> dict:
    """Fetch repository metadata, README, and dependency manifest from GitHub."""
    repo_clean = repo.removesuffix(".git")
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        repo_res = await client.get(
            f"https://api.github.com/repos/{owner}/{repo_clean}",
            headers=headers,
        )
        repo_res.raise_for_status()
        info = repo_res.json()

        readme_text = ""
        readme_res = await client.get(
            f"https://api.github.com/repos/{owner}/{repo_clean}/readme",
            headers=headers,
        )
        if readme_res.status_code == 200:
            readme_json = readme_res.json()
            encoded = readme_json.get("content", "")
            if encoded:
                try:
                    readme_text = base64.b64decode(encoded).decode("utf-8", errors="replace")
                except Exception:
                    readme_text = ""

        deps_summary = []
        for dep_file in ("requirements.txt", "pyproject.toml", "package.json"):
            dep_res = await client.get(
                f"https://raw.githubusercontent.com/{owner}/{repo_clean}/{info.get('default_branch', 'main')}/{dep_file}",
                headers={"User-Agent": USER_AGENT},
            )
            if dep_res.status_code == 200 and dep_res.text.strip():
                deps_summary.append(f"{dep_file}: {_clean_text(dep_res.text, 600)}")
                break

    description = info.get("description") or ""
    stars = info.get("stargazers_count", 0)
    language = info.get("language") or "Unknown"

    parts = [f"Repo: {info.get('full_name', f'{owner}/{repo_clean}')} ({language}, ★ {stars})"]
    if description:
        parts.append(f"Description: {description}")
    if deps_summary:
        parts.append(deps_summary[0])
    if readme_text:
        parts.append(f"README excerpt:\n{_clean_text(readme_text, 2800)}")

    return {
        "source_type": "github",
        "url": info.get("html_url") or f"https://github.com/{owner}/{repo_clean}",
        "title": info.get("full_name") or f"{owner}/{repo_clean}",
        "content": "\n\n".join(parts),
        "metadata": {
            "owner": owner,
            "repo": repo_clean,
            "stars": stars,
            "language": language,
            "topics": info.get("topics", [])[:8],
        },
    }


async def fetch_webpage(url: str) -> dict:
    """Fetch a webpage and extract its title and clean body text."""
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        res = await client.get(url, headers={"User-Agent": USER_AGENT})
        res.raise_for_status()

    soup = BeautifulSoup(res.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
        tag.decompose()

    title = ""
    if soup.title and soup.title.string:
        title = _clean_text(soup.title.string, 200)

    meta_desc = ""
    meta_tag = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"}
    )
    if meta_tag and meta_tag.get("content"):
        meta_desc = _clean_text(meta_tag["content"], 500)

    body_text = _clean_text(soup.get_text(" ", strip=True), 3500)
    content = f"{meta_desc}\n\n{body_text}".strip() if meta_desc else body_text

    return {
        "source_type": "webpage",
        "url": str(res.url),
        "title": title or urlparse(url).netloc or url,
        "content": content,
        "metadata": {"domain": urlparse(str(res.url)).netloc},
    }


async def fetch_url(url: str) -> dict:
    """Smart fetcher supporting arXiv, GitHub repos, and general webpages."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("URL is required")

    arxiv_match = ARXIV_ID_RE.search(raw)
    if arxiv_match and ("arxiv.org" in raw.lower() or raw.replace(".", "").isdigit()):
        return await fetch_arxiv_paper(arxiv_match.group(1))

    gh_match = GITHUB_REPO_RE.search(raw)
    if gh_match:
        return await fetch_github_repo(gh_match.group(1), gh_match.group(2))

    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"

    return await fetch_webpage(raw)


async def search_arxiv(query: str, max_results: int = 5) -> list[dict]:
    """Search arXiv papers via Atom API with fast timeout and Hugging Face + web fallbacks."""
    api_url = (
        f"https://export.arxiv.org/api/query?"
        f"search_query=all:{quote_plus(query)}&start=0&max_results={max_results}"
    )
    try:
        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True) as client:
            res = await client.get(api_url, headers={"User-Agent": USER_AGENT})
            res.raise_for_status()

        root = ET.fromstring(res.text)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        results = []
        for entry in root.findall("atom:entry", ns):
            url = (entry.findtext("atom:id", default="", namespaces=ns) or "").strip()
            title = _clean_text(entry.findtext("atom:title", default="", namespaces=ns), 250)
            summary = _clean_text(entry.findtext("atom:summary", default="", namespaces=ns), 500)
            published = (entry.findtext("atom:published", default="", namespaces=ns) or "")[:10]
            authors = [
                a.findtext("atom:name", default="", namespaces=ns).strip()
                for a in entry.findall("atom:author", ns)
            ]
            results.append(
                {
                    "title": title,
                    "url": url,
                    "published": published,
                    "authors": authors[:4],
                    "summary": summary,
                }
            )
        if results:
            return results
    except Exception:
        pass

    # Fast fallback: Hugging Face Papers API + DuckDuckGo site:arxiv.org
    fallback_results: list[dict] = []
    try:
        hf = await search_huggingface(query, kind="papers", max_results=max_results)
        for p in hf.get("papers") or []:
            fallback_results.append(
                {
                    "title": p.get("title") or p.get("id") or "Untitled Paper",
                    "url": p.get("arxiv_url") or p.get("url") or "",
                    "published": "",
                    "authors": [],
                    "summary": p.get("summary") or "",
                }
            )
    except Exception:
        pass

    if not fallback_results:
        try:
            web_hits = await web_search(f"site:arxiv.org {query}", max_results=max_results)
            for hit in web_hits:
                fallback_results.append(
                    {
                        "title": hit.get("title") or "arXiv Result",
                        "url": hit.get("url") or "",
                        "published": "",
                        "authors": [],
                        "summary": hit.get("snippet") or "",
                    }
                )
        except Exception:
            pass

    return fallback_results[:max_results]


async def search_github(query: str, max_results: int = 5) -> list[dict]:
    """Search public GitHub repositories scoped to code/ML topics instead of generic noise."""
    cleaned_words = [
        w for w in re.sub(r"[^A-Za-z0-9\-_+]", " ", query or "").split()
        if len(w) > 1 and w.lower() not in {
            "the", "for", "and", "with", "from", "using", "via", "based",
            "into", "approach", "method", "paper", "study", "analysis",
        }
    ]
    scoped_q = " ".join(cleaned_words[:6]).strip() or (query or "").strip()[:80]
    if "language:" not in scoped_q.lower():
        scoped_q = f"{scoped_q} in:name,description,readme"

    api_url = (
        f"https://api.github.com/search/repositories?"
        f"q={quote_plus(scoped_q)}&sort=stars&order=desc&per_page={max_results}"
    )
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
        res = await client.get(
            api_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/vnd.github+json",
            },
        )
        res.raise_for_status()
        items = res.json().get("items", [])

    return [
        {
            "name": item.get("full_name"),
            "url": item.get("html_url"),
            "description": _clean_text(item.get("description") or "", 300),
            "stars": item.get("stargazers_count", 0),
            "language": item.get("language") or "Unknown",
            "topics": (item.get("topics") or [])[:6],
        }
        for item in items
    ]


async def _fetch_readme_excerpt(owner: str, repo: str, branch: str = "main") -> dict:
    """Fetch repo metadata + short README excerpt quickly for Gatekeeper verification."""
    repo_clean = repo.removesuffix(".git")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    try:
        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True) as client:
            repo_res, readme_res = await asyncio.gather(
                client.get(f"https://api.github.com/repos/{owner}/{repo_clean}", headers=headers),
                client.get(f"https://api.github.com/repos/{owner}/{repo_clean}/readme", headers=headers),
                return_exceptions=True,
            )
            info = repo_res.json() if (not isinstance(repo_res, Exception) and repo_res.status_code == 200) else {}
            readme_text = ""
            if not isinstance(readme_res, Exception) and readme_res.status_code == 200:
                encoded = (readme_res.json() or {}).get("content", "")
                if encoded:
                    readme_text = base64.b64decode(encoded).decode("utf-8", errors="replace")
            if not readme_text and info:
                raw_url = f"https://raw.githubusercontent.com/{owner}/{repo_clean}/{info.get('default_branch', branch)}/README.md"
                raw_res = await client.get(raw_url, headers={"User-Agent": USER_AGENT})
                if raw_res.status_code == 200:
                    readme_text = raw_res.text
        return {
            "name": info.get("full_name") or f"{owner}/{repo_clean}",
            "url": info.get("html_url") or f"https://github.com/{owner}/{repo_clean}",
            "description": _clean_text(info.get("description") or "", 300),
            "stars": info.get("stargazers_count", 0),
            "language": info.get("language") or "Unknown",
            "readme_excerpt": _clean_text(readme_text, 900),
        }
    except Exception:
        return {}


async def discover_grounded_github_repos(
    paper_title: str,
    paper_url: str = "",
    paper_content: str = "",
    max_candidates: int = 6,
) -> list[dict]:
    """
    High-signal repo discovery:
    1. Direct GitHub URLs inside the paper text/notes.
    2. Official `githubRepo` metadata from Hugging Face Papers API (when arXiv ID exists).
    3. Quoted arXiv ID search + Python/title-keyword GitHub searches with README excerpts.
    """
    candidates_by_url: dict[str, dict] = {}
    arxiv_match = ARXIV_ID_RE.search(paper_url or "") or ARXIV_ID_RE.search(paper_content or "")
    arxiv_base_id = arxiv_match.group(1).split("v")[0] if arxiv_match else ""

    # 1. Extract explicit GitHub links mentioned in paper text / content
    direct_repos: list[tuple[str, str]] = []
    for m in GITHUB_REPO_RE.finditer(paper_content or ""):
        owner, repo = m.group(1), m.group(2).removesuffix(".git")
        if owner.lower() not in {"sponsors", "topics", "search", "features", "orgs"}:
            direct_repos.append((owner, repo))

    # 2. Check Hugging Face Papers API for linked official GitHub repository
    if arxiv_base_id:
        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
                hf_res = await client.get(
                    f"https://huggingface.co/api/papers/{quote_plus(arxiv_base_id)}",
                    headers={"User-Agent": USER_AGENT},
                )
                if hf_res.status_code == 200:
                    hf_data = hf_res.json() or {}
                    gh_url = str(hf_data.get("githubRepo") or "").strip()
                    gm = GITHUB_REPO_RE.search(gh_url)
                    if gm:
                        direct_repos.insert(0, (gm.group(1), gm.group(2)))
        except Exception:
            pass

    if direct_repos:
        fetched = await asyncio.gather(
            *[_fetch_readme_excerpt(o, r) for o, r in direct_repos[:3]],
            return_exceptions=True,
        )
        for item in fetched:
            if isinstance(item, dict) and item.get("url"):
                item["paper_linked"] = True
                candidates_by_url[item["url"].lower()] = item

    # 3. Scoped GitHub queries (arXiv ID + Python title terms)
    search_tasks = []
    if arxiv_base_id:
        search_tasks.append(search_github(f'"{arxiv_base_id}"', max_results=4))
    clean_title = re.sub(r"[^A-Za-z0-9\s\-+]", " ", paper_title or "").strip()
    title_words = [
        w for w in clean_title.split()
        if len(w) > 1 and w.lower() not in {
            "the", "for", "and", "with", "from", "using", "via", "based",
            "is", "are", "all", "you", "need", "a", "an", "in", "on", "of", "to",
        }
    ]
    if title_words:
        q_py = f'{" ".join(title_words[:5])} language:Python'
        search_tasks.append(search_github(q_py, max_results=max_candidates))

    search_results = await asyncio.gather(*search_tasks, return_exceptions=True)
    raw_hits: list[dict] = []
    for res in search_results:
        if isinstance(res, list):
            raw_hits.extend(res)

    # Hydrate README excerpts for top unvisited hits so Verifier inspects actual repo READMEs
    to_hydrate: list[tuple[str, str, dict]] = []
    for hit in raw_hits:
        u = str(hit.get("url") or "").strip()
        if not u or u.lower() in candidates_by_url:
            continue
        gm = GITHUB_REPO_RE.search(u)
        if gm:
            to_hydrate.append((gm.group(1), gm.group(2), hit))
        if len(to_hydrate) >= max_candidates:
            break

    if to_hydrate:
        hydrated = await asyncio.gather(
            *[_fetch_readme_excerpt(o, r) for o, r, _ in to_hydrate],
            return_exceptions=True,
        )
        for (_, _, hit), full in zip(to_hydrate, hydrated):
            merged = dict(hit)
            if isinstance(full, dict) and full.get("url"):
                merged.update({k: v for k, v in full.items() if v})
            u_key = str(merged.get("url") or "").lower()
            if u_key and u_key not in candidates_by_url:
                candidates_by_url[u_key] = merged

    return list(candidates_by_url.values())[: max_candidates + 2]


async def search_huggingface(query: str, kind: str = "all", max_results: int = 4) -> dict:
    """Search Hugging Face Hub for models, datasets, and papers."""
    normalized_kind = (kind or "all").strip().lower()
    limit = max(1, min(int(max_results or 4), 10))
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    results: dict[str, list[dict]] = {"models": [], "datasets": [], "papers": []}

    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers=headers, follow_redirects=True) as client:
        if normalized_kind in ("all", "models", "model"):
            try:
                resp = await client.get(
                    "https://huggingface.co/api/models",
                    params={"search": query, "sort": "downloads", "direction": -1, "limit": limit},
                )
                if resp.status_code == 200:
                    for item in resp.json()[:limit]:
                        repo_id = item.get("id") or item.get("modelId") or ""
                        if not repo_id:
                            continue
                        results["models"].append(
                            {
                                "id": repo_id,
                                "url": f"https://huggingface.co/{repo_id}",
                                "pipeline_tag": item.get("pipeline_tag") or "",
                                "downloads": item.get("downloads", 0),
                                "likes": item.get("likes", 0),
                                "tags": (item.get("tags") or [])[:6],
                            }
                        )
            except Exception:
                pass

        if normalized_kind in ("all", "datasets", "dataset"):
            try:
                resp = await client.get(
                    "https://huggingface.co/api/datasets",
                    params={"search": query, "sort": "downloads", "direction": -1, "limit": limit},
                )
                if resp.status_code == 200:
                    for item in resp.json()[:limit]:
                        repo_id = item.get("id") or ""
                        if not repo_id:
                            continue
                        results["datasets"].append(
                            {
                                "id": repo_id,
                                "url": f"https://huggingface.co/datasets/{repo_id}",
                                "downloads": item.get("downloads", 0),
                                "likes": item.get("likes", 0),
                                "tags": (item.get("tags") or [])[:6],
                            }
                        )
            except Exception:
                pass

        if normalized_kind in ("all", "papers", "paper"):
            try:
                resp = await client.get(
                    "https://huggingface.co/api/papers",
                    params={"q": query, "limit": limit},
                )
                if resp.status_code == 200:
                    raw_papers = resp.json()
                    if isinstance(raw_papers, list):
                        for item in raw_papers[:limit]:
                            paper = item.get("paper") or item
                            paper_id = paper.get("id") or ""
                            if not paper_id:
                                continue
                            results["papers"].append(
                                {
                                    "id": paper_id,
                                    "title": _clean_text(paper.get("title") or item.get("title") or paper_id, 200),
                                    "url": f"https://huggingface.co/papers/{paper_id}",
                                    "arxiv_url": f"https://arxiv.org/abs/{paper_id}",
                                    "summary": _clean_text(paper.get("summary") or "", 400),
                                    "upvotes": paper.get("upvotes", 0),
                                }
                            )
            except Exception:
                pass

    return results


async def web_search(query: str, max_results: int = 5) -> list[dict]:
    """Search the web via DuckDuckGo HTML with Wikipedia fallback."""
    results = []
    try:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
            res = await client.post(
                "https://html.duckduckgo.com/html/",
                data={"q": query},
                headers={"User-Agent": "Mozilla/5.0"},
            )
            if res.status_code == 200:
                soup = BeautifulSoup(res.text, "html.parser")
                for item in soup.select(".result")[:max_results]:
                    link = item.select_one(".result__a")
                    snippet = item.select_one(".result__snippet")
                    if link:
                        results.append(
                            {
                                "title": _clean_text(link.get_text(" ", strip=True), 200),
                                "url": link.get("href", ""),
                                "snippet": _clean_text(
                                    snippet.get_text(" ", strip=True) if snippet else "",
                                    350,
                                ),
                            }
                        )
    except Exception:
        results = []

    if results:
        return results

    # Fallback to Wikipedia OpenSearch API
    wiki_url = (
        f"https://en.wikipedia.org/w/api.php?action=opensearch"
        f"&search={quote_plus(query)}&limit={max_results}&namespace=0&format=json"
    )
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        wres = await client.get(wiki_url, headers={"User-Agent": USER_AGENT})
        wres.raise_for_status()
        payload = wres.json()

    titles = payload[1] if len(payload) > 1 else []
    descs = payload[2] if len(payload) > 2 else []
    urls = payload[3] if len(payload) > 3 else []
    return [
        {
            "title": titles[i],
            "url": urls[i] if i < len(urls) else "",
            "snippet": descs[i] if i < len(descs) else "",
        }
        for i in range(len(titles))
    ]


def extract_pdf_upload(file_bytes: bytes, filename: str) -> dict:
    """Extract title, page count, and text preview from an uploaded PDF file."""
    reader = PdfReader(io.BytesIO(file_bytes))
    num_pages = len(reader.pages)
    extracted_pages = []
    for page in reader.pages[:8]:
        txt = page.extract_text() or ""
        if txt.strip():
            extracted_pages.append(txt.strip())

    meta_title = ""
    if reader.metadata and getattr(reader.metadata, "title", None):
        meta_title = str(reader.metadata.title).strip()

    clean_name = filename.rsplit(".", 1)[0].replace("_", " ").replace("-", " ").strip()
    title = meta_title or clean_name or "Uploaded Research PDF"
    content = _clean_text("\n\n".join(extracted_pages), 5000)

    return {
        "source_type": "pdf",
        "title": title[:240],
        "content": content,
        "metadata": {
            "filename": filename,
            "pages": num_pages,
        },
    }

