import React, { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import {
  Play,
  Square,
  Save,
  X,
  Plus,
  Check,
  AlertCircle,
  FileCode,
  FileText,
  ListChecks,
  Sparkles,
  Terminal,
  Loader2,
  BookOpen,
  Package,
  ArrowUpRight,
  ExternalLink,
  Wrench,
  ShieldCheck,
  History,
  Download,
  Upload,
  Pencil,
  Trash2,
  Image as ImageIcon,
} from 'lucide-react';
import CodeMirrorEditor from './CodeMirrorEditor';
import UnifiedDiffViewer from './UnifiedDiffViewer';
import { useTheme } from '../utils/theme';
import { getLLMHeaders } from '../utils/llmConfig';

const API_BASE = import.meta.env.VITE_API_URL || '/api';

function getAuthHeaders() {
  try {
    const token = localStorage.getItem('rg_token');
    return token ? { Authorization: `Bearer ${token}` } : {};
  } catch {
    return {};
  }
}

function formatBytes(bytes = 0) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

const ANSI_ESCAPE_RE = new RegExp(
  `${String.fromCharCode(27)}(?:\\[[0-9;?]*[ -/]*[@-~]|\\][^${String.fromCharCode(7)}${String.fromCharCode(27)}]*(?:${String.fromCharCode(7)}|${String.fromCharCode(27)}\\\\)|[@-Z\\\\-_])`,
  'g'
);

function stripAnsi(text = '') {
  return String(text || '').replace(ANSI_ESCAPE_RE, '');
}

async function readSseStream(response, onEvent) {
  const reader = response.body?.getReader();
  if (!reader) throw new Error('Streaming not supported by browser');
  const decoder = new TextDecoder();
  let buffer = '';
  const flushFrames = (chunk, isFinal = false) => {
    const parts = chunk.split(/\r?\n\r?\n/);
    const remainder = isFinal ? '' : parts.pop() || '';
    for (const part of parts) {
      const dataLines = [];
      for (const rawLine of part.split(/\r?\n/)) {
        const line = rawLine.trimEnd();
        if (!line || line.startsWith(':')) continue;
        if (line.startsWith('data:')) {
          dataLines.push(line.slice(5).trimStart());
        }
      }
      if (dataLines.length === 0) continue;
      const jsonStr = dataLines.join('\n').trim();
      if (!jsonStr) continue;
      let parsed;
      try {
        parsed = JSON.parse(jsonStr);
      } catch {
        continue;
      }
      onEvent(parsed);
    }
    return remainder;
  };
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        buffer += decoder.decode();
        if (buffer.trim()) {
          flushFrames(buffer, true);
        }
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      buffer = flushFrames(buffer, false);
    }
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // ignore reader cleanup error
    }
  }
}

export default function SandboxIDE({
  workspaceId,
  paperNodes = [],
  initialPaperNodeId = '',
  sandboxNodeId = '',
  sandboxNodeTitle = '',
  onClose,
  onLogResult,
  onGraphChanged,
  onSandboxNodeChange,
}) {
  const { theme } = useTheme();

  // Active sandbox node scope (can transition from '' -> new code_node_id after /autopilot)
  const [createdSandboxNodeId, setCreatedSandboxNodeId] = useState('');
  const [createdSandboxTitle, setCreatedSandboxTitle] = useState('');
  const activeSandboxNodeId = sandboxNodeId || createdSandboxNodeId || '';
  const activeSandboxTitle = sandboxNodeTitle || createdSandboxTitle || '';

  // Sandbox metadata, files, runs & usage
  const [loadingState, setLoadingState] = useState(true);
  const [stateError, setStateError] = useState('');
  const [depsNotice, setDepsNotice] = useState('');
  const [depsError, setDepsError] = useState('');
  const [meta, setMeta] = useState(null);
  const [files, setFiles] = useState([]);
  const [openTabs, setOpenTabs] = useState([]);
  const [artifacts, setArtifacts] = useState([]);
  const [artifactUrls, setArtifactUrls] = useState({});
  const [runs, setRuns] = useState([]);
  const [usage, setUsage] = useState(null);
  const [dependencies, setDependencies] = useState({
    has_requirements: false,
    installed: [],
    missing: [],
  });

  // Left sidebar navigation & file CRUD state
  const [sidebarTab, setSidebarTab] = useState('files'); // 'files' | 'tasks' | 'dialogue' | 'runs'
  const [creatingFile, setCreatingFile] = useState(false);
  const [newFileName, setNewFileName] = useState('');
  const [newFileError, setNewFileError] = useState('');
  const [creatingFileBusy, setCreatingFileBusy] = useState(false);
  const [renamingFile, setRenamingFile] = useState(null);
  const [renameTarget, setRenameTarget] = useState('');
  const [renamingBusy, setRenamingBusy] = useState(false);
  const [uploadingFile, setUploadingFile] = useState(false);
  const [downloadingZip, setDownloadingZip] = useState(false);

  // Empty-state paper scaffold state
  const [selectedNodeId, setSelectedNodeId] = useState('');
  const [paperTitleInput, setPaperTitleInput] = useState('');
  const [paperContentInput, setPaperContentInput] = useState('');
  const [scaffolding, setScaffolding] = useState(false);
  const [scaffoldError, setScaffoldError] = useState('');

  // Active editor state
  const [activeFile, setActiveFile] = useState('');
  const [code, setCode] = useState('');
  const [savedCode, setSavedCode] = useState('');
  const [loadingFile, setLoadingFile] = useState(false);
  const [fileError, setFileError] = useState('');
  const [saving, setSaving] = useState(false);
  const [saveNotice, setSaveNotice] = useState('');
  const [pendingSwitchFile, setPendingSwitchFile] = useState(null);

  // Live streaming execution state
  const [running, setRunning] = useState(false);
  const [activeRunId, setActiveRunId] = useState(null);
  const [runResult, setRunResult] = useState(null);
  const [lastRunFile, setLastRunFile] = useState('');
  const [runError, setRunError] = useState('');
  const [loggingToGraph, setLoggingToGraph] = useState(false);
  const [loggedSuccess, setLoggedSuccess] = useState(false);
  const [logResultError, setLogResultError] = useState('');

  // AI tweak & two-agent verification state
  const [tweakInstruction, setTweakInstruction] = useState('');
  const [tweaking, setTweaking] = useState(false);
  const [tweakError, setTweakError] = useState('');
  const [tweakSuggestion, setTweakSuggestion] = useState(null);
  const [applyingTweak, setApplyingTweak] = useState(false);
  const [tweakNotice, setTweakNotice] = useState('');
  const [togglingTaskId, setTogglingTaskId] = useState(null);
  const [installingDeps, setInstallingDeps] = useState(false);
  const [verifyingLoop, setVerifyingLoop] = useState(false);
  const [liveLoopEvents, setLiveLoopEvents] = useState([]);

  const newFileInputRef = useRef(null);
  const uploadInputRef = useRef(null);
  const terminalBodyRef = useRef(null);
  const savingRef = useRef(false);
  const didInitPaperRef = useRef(false);

  const isDirty = Boolean(activeFile) && code !== savedCode;

  const normalizedPapers = useMemo(() => {
    if (!Array.isArray(paperNodes)) return [];
    return paperNodes.map((n) => ({
      id: n.id,
      title: n.data?.title || n.data?.label || n.title || 'Untitled Paper',
      url: n.data?.url || n.url || '',
      content:
        n.data?.content ||
        n.data?.summary ||
        n.data?.description ||
        n.content ||
        '',
    }));
  }, [paperNodes]);

  useEffect(() => {
    if (normalizedPapers.length === 0 || didInitPaperRef.current) return;
    const preferred = initialPaperNodeId
      ? normalizedPapers.find((p) => String(p.id) === String(initialPaperNodeId))
      : null;
    if (preferred) {
      didInitPaperRef.current = true;
      setSelectedNodeId(String(preferred.id));
      setPaperTitleInput(preferred.title);
      setPaperContentInput(preferred.content);
    } else if (!selectedNodeId && !paperTitleInput) {
      didInitPaperRef.current = true;
      const first = normalizedPapers[0];
      setSelectedNodeId(String(first.id));
      setPaperTitleInput(first.title);
      setPaperContentInput(first.content);
    }
  }, [normalizedPapers, initialPaperNodeId, selectedNodeId, paperTitleInput]);

  const buildScopeQuery = useCallback(
    (overrideId = undefined) => {
      const id = overrideId !== undefined ? overrideId : activeSandboxNodeId;
      return id ? `sandbox_node_id=${encodeURIComponent(id)}` : '';
    },
    [activeSandboxNodeId]
  );

  const scopeQuery = buildScopeQuery();

  // Scroll terminal to bottom whenever output or errors update
  useEffect(() => {
    const el = terminalBodyRef.current;
    if (!el) return undefined;
    const raf = requestAnimationFrame(() => {
      el.scrollTop = el.scrollHeight;
    });
    return () => cancelAnimationFrame(raf);
  }, [running, runResult?.stdout, runResult?.stderr, runError]);

  // Fetch authenticated Blob URLs for plot artifacts
  useEffect(() => {
    let cancelled = false;
    const createdUrls = [];
    async function loadImages() {
      if (!workspaceId || !artifacts.length) {
        setArtifactUrls({});
        return;
      }
      const next = {};
      for (const path of artifacts) {
        try {
          const res = await fetch(
            `${API_BASE}/workspaces/${workspaceId}/sandbox/artifact?path=${encodeURIComponent(
              path
            )}${scopeQuery ? `&${scopeQuery}` : ''}`,
            { headers: { ...getAuthHeaders() } }
          );
          if (!res.ok) continue;
          const blob = await res.blob();
          const url = URL.createObjectURL(blob);
          createdUrls.push(url);
          next[path] = url;
        } catch {
          // ignore broken preview
        }
      }
      if (!cancelled) setArtifactUrls(next);
    }
    loadImages();
    return () => {
      cancelled = true;
      createdUrls.forEach((u) => URL.revokeObjectURL(u));
    };
  }, [workspaceId, scopeQuery, artifacts]);

  const loadFile = useCallback(
    async (filePath, overrideSandboxNodeId = undefined) => {
      if (!workspaceId || !filePath) return null;
      const sq = buildScopeQuery(overrideSandboxNodeId);
      setLoadingFile(true);
      setFileError('');
      setPendingSwitchFile(null);
      try {
        const res = await fetch(
          `${API_BASE}/workspaces/${workspaceId}/sandbox/file?path=${encodeURIComponent(
            filePath
          )}${sq ? `&${sq}` : ''}`,
          { headers: { ...getAuthHeaders() } }
        );
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || `Failed to load ${filePath}`);
        }
        const data = await res.json();
        const loadedPath = data.path || filePath;
        const loadedContent = data.content ?? '';
        setActiveFile(loadedPath);
        setOpenTabs((prev) => (prev.includes(loadedPath) ? prev : [...prev, loadedPath]));
        setCode(loadedContent);
        setSavedCode(loadedContent);
        setTweakSuggestion(null);
        setTweakError('');
        return { path: loadedPath, content: loadedContent };
      } catch (err) {
        setFileError(err.message || 'Could not open file.');
        return null;
      } finally {
        setLoadingFile(false);
      }
    },
    [workspaceId, buildScopeQuery]
  );

  const fetchSandboxState = useCallback(
    async (preferredFile = null, options = {}) => {
      if (!workspaceId) return;
      const { sandboxNodeIdOverride = undefined, forceReload = false } = options;
      const sq = buildScopeQuery(sandboxNodeIdOverride);
      setLoadingState(true);
      setStateError('');
      try {
        const res = await fetch(
          `${API_BASE}/workspaces/${workspaceId}/sandbox/state${
            sq ? `?${sq}` : ''
          }`,
          { headers: { ...getAuthHeaders() } }
        );
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || 'Failed to load sandbox state');
        }
        const data = await res.json();
        const fileList = Array.isArray(data.files) ? data.files : [];
        setMeta(data.meta ?? null);
        setUsage(data.usage ?? null);
        setRuns(Array.isArray(data.runs) ? data.runs : []);
        setArtifacts(Array.isArray(data.artifacts) ? data.artifacts : []);
        if (data.meta?.verification?.ran) {
          setRunResult((prev) =>
            prev || {
              stdout: data.meta.verification.stdout || '',
              stderr: data.meta.verification.stderr || '',
              exit_code: data.meta.verification.exit_code,
              duration_ms: data.meta.verification.duration_ms || 0,
              artifacts: data.meta.verification.artifacts || data.artifacts || [],
            }
          );
          setLastRunFile((prev) => prev || data.meta.verification.entry_file || 'main.py');
        }
        setFiles(fileList);
        setOpenTabs((prev) => prev.filter((t) => fileList.includes(t)));
        setDependencies(
          data.dependencies || {
            has_requirements: false,
            installed: [],
            missing: [],
          }
        );

        const target =
          (preferredFile && fileList.includes(preferredFile) && preferredFile) ||
          (activeFile && fileList.includes(activeFile) && activeFile) ||
          (fileList.includes('main.py') && 'main.py') ||
          fileList[0] ||
          '';

        if (target && (forceReload || target !== activeFile)) {
          await loadFile(target, sandboxNodeIdOverride);
        } else if (!target) {
          setActiveFile('');
          setCode('');
          setSavedCode('');
        }
      } catch (err) {
        setStateError(err.message || 'Unable to connect to sandbox service.');
      } finally {
        setLoadingState(false);
      }
    },
    [workspaceId, buildScopeQuery, activeFile, loadFile]
  );

  useEffect(() => {
    fetchSandboxState(null, { sandboxNodeIdOverride: activeSandboxNodeId, forceReload: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workspaceId, activeSandboxNodeId]);

  const handleSave = useCallback(
    async (overrideContent = null, overridePath = null) => {
      const targetPath = overridePath || activeFile;
      const targetContent = overrideContent !== null ? overrideContent : code;
      if (!workspaceId || !targetPath || savingRef.current) return false;

      savingRef.current = true;
      setSaving(true);
      setFileError('');
      try {
        const res = await fetch(
          `${API_BASE}/workspaces/${workspaceId}/sandbox/file`,
          {
            method: 'PUT',
            headers: {
              'Content-Type': 'application/json',
              ...getAuthHeaders(),
            },
            body: JSON.stringify({
              path: targetPath,
              content: targetContent,
              ...(activeSandboxNodeId ? { sandbox_node_id: activeSandboxNodeId } : {}),
            }),
          }
        );
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || 'Failed to save file');
        }
        if (targetPath === activeFile) {
          setSavedCode(targetContent);
        }
        setFiles((prev) => (prev.includes(targetPath) ? prev : [...prev, targetPath].sort()));
        setSaveNotice('Saved');
        setTimeout(() => setSaveNotice(''), 1800);
        if (targetPath === 'requirements.txt') {
          fetchSandboxState(targetPath);
        }
        return true;
      } catch (err) {
        setFileError(err.message || 'Failed to save file.');
        return false;
      } finally {
        savingRef.current = false;
        setSaving(false);
      }
    },
    [workspaceId, activeSandboxNodeId, activeFile, code, fetchSandboxState]
  );

  useEffect(() => {
    const handleKeyDown = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault();
        if (activeFile && !savingRef.current) handleSave();
      } else if (e.key === 'Escape') {
        e.preventDefault();
        if (pendingSwitchFile) {
          setPendingSwitchFile(null);
        } else if (renamingFile) {
          setRenamingFile(null);
        } else if (creatingFile) {
          setCreatingFile(false);
          setNewFileName('');
          setNewFileError('');
        } else {
          onClose?.();
        }
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [activeFile, handleSave, onClose, pendingSwitchFile, renamingFile, creatingFile]);

  useEffect(() => {
    if (creatingFile && newFileInputRef.current) {
      newFileInputRef.current.focus();
    }
  }, [creatingFile]);

  const handleSelectFile = (path) => {
    if (path === activeFile) return;
    if (isDirty) {
      setPendingSwitchFile(path);
      return;
    }
    loadFile(path);
  };

  const handleCloseTab = (e, path) => {
    e.stopPropagation();
    const remaining = openTabs.filter((t) => t !== path);
    setOpenTabs(remaining);
    if (path === activeFile) {
      const next = remaining[remaining.length - 1] || files.find((f) => f !== path) || '';
      if (next) loadFile(next);
      else {
        setActiveFile('');
        setCode('');
        setSavedCode('');
      }
    }
  };

  const handleConfirmSwitch = async (saveFirst) => {
    const nextPath = pendingSwitchFile;
    if (!nextPath) return;
    if (saveFirst) {
      const ok = await handleSave();
      if (!ok) return;
    }
    setPendingSwitchFile(null);
    loadFile(nextPath);
  };

  const handleCreateFile = async (e) => {
    e.preventDefault();
    const trimmed = newFileName.trim().replace(/^\/+/, '');
    if (!trimmed) {
      setNewFileError('Enter a filename, e.g. model.py');
      return;
    }
    if (files.includes(trimmed)) {
      setNewFileError('File already exists');
      return;
    }
    setCreatingFileBusy(true);
    setNewFileError('');
    try {
      const starter = trimmed.endsWith('.py') ? `# ${trimmed}\n` : '';
      const res = await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/file`,
        {
          method: 'PUT',
          headers: {
            'Content-Type': 'application/json',
            ...getAuthHeaders(),
          },
          body: JSON.stringify({
            path: trimmed,
            content: starter,
            ...(activeSandboxNodeId ? { sandbox_node_id: activeSandboxNodeId } : {}),
          }),
        }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || 'Could not create file');
      }
      setCreatingFile(false);
      setNewFileName('');
      await fetchSandboxState(trimmed, { forceReload: true });
    } catch (err) {
      setNewFileError(err.message || 'Could not create file');
    } finally {
      setCreatingFileBusy(false);
    }
  };

  const handleDeleteFile = async (e, targetPath) => {
    e.stopPropagation();
    if (!workspaceId || !targetPath) return;
    setFileError('');
    try {
      const res = await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/file?path=${encodeURIComponent(
          targetPath
        )}${scopeQuery ? `&${scopeQuery}` : ''}`,
        { method: 'DELETE', headers: { ...getAuthHeaders() } }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || 'Could not delete file');
      }
      const nextTabs = openTabs.filter((t) => t !== targetPath);
      setOpenTabs(nextTabs);
      if (pendingSwitchFile === targetPath) setPendingSwitchFile(null);
      if (activeFile === targetPath) {
        setActiveFile('');
      }
      await fetchSandboxState();
    } catch (err) {
      setFileError(err.message || 'Failed to delete file.');
    }
  };

  const handleSubmitRename = async (e) => {
    e.preventDefault();
    if (renamingBusy) return;
    const oldPath = renamingFile;
    const newPath = renameTarget.trim().replace(/^\/+/, '');
    if (!oldPath || !newPath || oldPath === newPath) {
      setRenamingFile(null);
      return;
    }
    if (files.includes(newPath)) {
      setFileError(`Cannot rename: "${newPath}" already exists.`);
      return;
    }
    setRenamingBusy(true);
    setFileError('');
    try {
      const res = await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/file/rename`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...getAuthHeaders(),
          },
          body: JSON.stringify({
            old_path: oldPath,
            new_path: newPath,
            ...(activeSandboxNodeId ? { sandbox_node_id: activeSandboxNodeId } : {}),
          }),
        }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || 'Rename failed');
      }
      setRenamingFile(null);
      setOpenTabs((prev) => prev.map((t) => (t === oldPath ? newPath : t)));
      if (activeFile === oldPath) setActiveFile(newPath);
      await fetchSandboxState(newPath, { forceReload: true });
    } catch (err) {
      setFileError(err.message || 'Failed to rename file.');
    } finally {
      setRenamingBusy(false);
    }
  };

  const handleUploadFile = async (e) => {
    const fileObj = e.target.files?.[0];
    e.target.value = '';
    if (!fileObj || !workspaceId) return;
    setUploadingFile(true);
    setFileError('');
    try {
      const form = new FormData();
      form.append('file', fileObj);
      if (activeSandboxNodeId) form.append('sandbox_node_id', activeSandboxNodeId);
      const res = await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/upload`,
        {
          method: 'POST',
          headers: { ...getAuthHeaders() },
          body: form,
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || 'Upload failed');
      }
      await fetchSandboxState(data.path, { forceReload: true });
    } catch (err) {
      setFileError(err.message || 'Failed to upload file.');
    } finally {
      setUploadingFile(false);
    }
  };

  const handleDownloadZip = async () => {
    if (!workspaceId || downloadingZip) return;
    setDownloadingZip(true);
    setFileError('');
    try {
      const res = await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/export.zip${
          scopeQuery ? `?${scopeQuery}` : ''
        }`,
        { headers: { ...getAuthHeaders() } }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || 'Could not export ZIP archive');
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `researchgraph_sandbox_${(activeSandboxNodeId || workspaceId).slice(0, 10)}.zip`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setFileError(err.message || 'Export failed.');
    } finally {
      setDownloadingZip(false);
    }
  };

  const handleScaffold = async (e) => {
    e.preventDefault();
    if (!paperTitleInput.trim() && !selectedNodeId) {
      setScaffoldError('Select a paper node or provide a paper title.');
      return;
    }
    setScaffolding(true);
    setScaffoldError('');
    try {
      const selectedPaper = normalizedPapers.find(
        (p) => String(p.id) === String(selectedNodeId)
      );
      let generatedFiles = [];
      let nextSandboxNodeId = activeSandboxNodeId;

      if (selectedNodeId && !activeSandboxNodeId) {
        const res = await fetch(
          `${API_BASE}/workspaces/${workspaceId}/sandbox/autopilot`,
          {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              ...getAuthHeaders(),
              ...getLLMHeaders(),
            },
            body: JSON.stringify({ node_id: selectedNodeId }),
          }
        );
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || 'Failed to build paper autopilot sandbox');
        }
        const data = await res.json();
        const sc = data.scaffold || {};
        const createdNodeId = String(data.code_node_id || data.sandbox_node_id || '');
        if (createdNodeId) {
          nextSandboxNodeId = createdNodeId;
          const nextTitle = sc.paper_title
            ? `Sandbox: ${sc.paper_title}`
            : activeSandboxTitle || `Sandbox: ${paperTitleInput.trim() || 'Reproduction'}`;
          setCreatedSandboxNodeId(createdNodeId);
          setCreatedSandboxTitle(nextTitle);
          onSandboxNodeChange?.(createdNodeId, nextTitle);
        }
        generatedFiles = Array.isArray(sc.files) ? sc.files : [];
        setMeta({
          paper_title: sc.paper_title,
          paper_url: sc.paper_url,
          summary: sc.summary,
          references: sc.references,
          tasks: sc.tasks,
          verification: sc.verification,
        });
        if (sc.verification?.ran) {
          setRunResult({
            stdout: sc.verification.stdout || '',
            stderr: sc.verification.stderr || '',
            exit_code: sc.verification.exit_code,
            duration_ms: sc.verification.duration_ms || 0,
            artifacts: sc.verification.artifacts || [],
          });
          setLastRunFile(sc.verification.entry_file || 'main.py');
          setLoggedSuccess(false);
        }
        if (onGraphChanged) await onGraphChanged();
      } else {
        const payload = {
          paper_title: paperTitleInput.trim(),
          paper_content: paperContentInput.trim(),
          paper_url: selectedPaper?.url || '',
          ...(selectedNodeId ? { node_id: selectedNodeId } : {}),
          ...(activeSandboxNodeId ? { sandbox_node_id: activeSandboxNodeId } : {}),
          auto_verify: true,
        };
        const res = await fetch(
          `${API_BASE}/workspaces/${workspaceId}/sandbox/scaffold`,
          {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              ...getAuthHeaders(),
              ...getLLMHeaders(),
            },
            body: JSON.stringify(payload),
          }
        );
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || 'Failed to generate coding sandbox');
        }
        const data = await res.json();
        generatedFiles = Array.isArray(data.files) ? data.files : [];
        setMeta(data.meta ?? null);
      }
      setFiles(generatedFiles);
      const defaultFile = generatedFiles.includes('main.py')
        ? 'main.py'
        : generatedFiles[0] || '';
      await fetchSandboxState(defaultFile, {
        sandboxNodeIdOverride: nextSandboxNodeId,
        forceReload: true,
      });
    } catch (err) {
      setScaffoldError(err.message || 'Scaffold generation failed.');
    } finally {
      setScaffolding(false);
    }
  };

  const handleInstallDependencies = async () => {
    if (!workspaceId || installingDeps) return;
    setInstallingDeps(true);
    setStateError('');
    setDepsError('');
    setDepsNotice('');
    try {
      const res = await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/install${
          scopeQuery ? `?${scopeQuery}` : ''
        }`,
        {
          method: 'POST',
          headers: { ...getAuthHeaders() },
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || 'Dependency installation failed');
      }
      if (data.dependencies) {
        setDependencies(data.dependencies);
      } else {
        await fetchSandboxState();
      }
      if (data.success === false) {
        const msg = (data.stderr || data.stdout || 'pip install failed. Check requirements.txt.').trim().slice(0, 260);
        setDepsError(msg);
        setStateError(msg);
      } else {
        const remainingMissing = data.dependencies?.missing?.length || 0;
        setDepsNotice(
          remainingMissing === 0
            ? 'All dependencies installed into .venv.'
            : `Install finished; still missing: ${data.dependencies.missing.join(', ')}`
        );
        setTimeout(() => setDepsNotice(''), 3500);
      }
    } catch (err) {
      const msg = err.message || 'Could not install dependencies.';
      setDepsError(msg);
      setStateError(msg);
    } finally {
      setInstallingDeps(false);
    }
  };

  const resolveRunEntryFile = () => {
    if (activeFile && activeFile.endsWith('.py')) return activeFile;
    if (files.includes('main.py')) return 'main.py';
    return files.find((f) => f.endsWith('.py')) || activeFile || '';
  };

  const handleClearTerminal = () => {
    setRunResult(null);
    setRunError('');
    setLastRunFile('');
    setLoggedSuccess(false);
    setLogResultError('');
  };

  const handleRunFile = async () => {
    const entry = resolveRunEntryFile();
    if (!entry) {
      setRunError('No Python entry file (.py) found to execute.');
      return;
    }
    if (running) return;
    if (isDirty) {
      const saved = await handleSave();
      if (!saved) return;
    }
    setRunning(true);
    setRunError('');
    setLoggedSuccess(false);
    setLogResultError('');
    setLastRunFile(entry);
    setRunResult({ stdout: '', stderr: '', exit_code: null, duration_ms: 0, artifacts: [] });

    const payload = {
      entry_file: entry,
      timeout: 30,
      ...(activeSandboxNodeId ? { sandbox_node_id: activeSandboxNodeId } : {}),
    };
    const streamController = new AbortController();
    const streamTimer = setTimeout(() => streamController.abort(), 45000);

    try {
      let gotDoneEvent = false;
      let shouldFallbackToSync = false;

      try {
        const streamRes = await fetch(
          `${API_BASE}/workspaces/${workspaceId}/sandbox/run/stream`,
          {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              ...getAuthHeaders(),
            },
            body: JSON.stringify(payload),
            signal: streamController.signal,
          }
        );

        if (!streamRes.ok) {
          const errData = await streamRes.json().catch(() => ({}));
          if ([400, 401, 403, 404, 429].includes(streamRes.status)) {
            throw new Error(errData.detail || `Execution request failed (${streamRes.status})`);
          }
          shouldFallbackToSync = true;
        } else if (streamRes.body) {
          await readSseStream(streamRes, (ev) => {
            if (ev.event === 'error') {
              throw new Error(ev.detail || 'Execution stream error');
            }
            if (ev.event === 'start') {
              setActiveRunId(ev.run_id || null);
            } else if (ev.event === 'chunk') {
              const cleanChunk = stripAnsi(ev.text || '');
              setRunResult((prev) => ({
                ...(prev || { exit_code: null, duration_ms: 0, artifacts: [] }),
                stdout: ev.stream === 'stdout' ? `${prev?.stdout || ''}${cleanChunk}` : prev?.stdout || '',
                stderr: ev.stream === 'stderr' ? `${prev?.stderr || ''}${cleanChunk}` : prev?.stderr || '',
              }));
            } else if (ev.event === 'done') {
              gotDoneEvent = true;
              setActiveRunId(null);
              setRunResult({
                stdout: stripAnsi(ev.stdout || ''),
                stderr: stripAnsi(ev.stderr || ''),
                exit_code: ev.exit_code,
                duration_ms: ev.duration_ms || 0,
                artifacts: Array.isArray(ev.artifacts) ? ev.artifacts : [],
              });
              if (Array.isArray(ev.artifacts)) setArtifacts(ev.artifacts);
            }
          });
          if (!gotDoneEvent) shouldFallbackToSync = true;
        } else {
          shouldFallbackToSync = true;
        }
      } catch (streamErr) {
        const msg = streamErr?.message || '';
        const isClientRejection =
          msg.includes('Execution request failed (4') || msg.includes('Execution stream error');
        if (isClientRejection) {
          throw streamErr;
        }
        shouldFallbackToSync = !gotDoneEvent;
      } finally {
        clearTimeout(streamTimer);
      }

      if (shouldFallbackToSync && !gotDoneEvent) {
        const fallbackRes = await fetch(
          `${API_BASE}/workspaces/${workspaceId}/sandbox/run`,
          {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              ...getAuthHeaders(),
            },
            body: JSON.stringify(payload),
          }
        );
        const fallbackData = await fallbackRes.json().catch(() => ({}));
        if (!fallbackRes.ok) {
          throw new Error(fallbackData.detail || 'Execution request failed');
        }
        setRunResult({
          stdout: stripAnsi(fallbackData.stdout || ''),
          stderr: stripAnsi(fallbackData.stderr || ''),
          exit_code: fallbackData.exit_code,
          duration_ms: fallbackData.duration_ms || 0,
          artifacts: Array.isArray(fallbackData.artifacts) ? fallbackData.artifacts : [],
        });
        if (Array.isArray(fallbackData.artifacts)) setArtifacts(fallbackData.artifacts);
      }

      await fetchSandboxState(activeFile || entry);
    } catch (err) {
      setRunError(stripAnsi(err?.message || 'Failed to execute script.'));
    } finally {
      clearTimeout(streamTimer);
      setActiveRunId(null);
      setRunning(false);
    }
  };

  const handleStopRun = async () => {
    if (!workspaceId || !activeRunId) return;
    try {
      await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/run/${encodeURIComponent(
          activeRunId
        )}/stop`,
        { method: 'POST', headers: { ...getAuthHeaders() } }
      );
    } catch {
      // ignore stop errors
    }
  };

  const handleVerifyLoop = async () => {
    if (!workspaceId || verifyingLoop) return;
    if (isDirty) {
      const saved = await handleSave();
      if (!saved) return;
    }
    setVerifyingLoop(true);
    setRunError('');
    setLoggedSuccess(false);
    setLogResultError('');
    setSidebarTab('dialogue');
    setLiveLoopEvents([]);
    try {
      const res = await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/verify-loop/stream`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...getAuthHeaders(),
            ...getLLMHeaders(),
          },
          body: JSON.stringify({
            ...(activeSandboxNodeId ? { sandbox_node_id: activeSandboxNodeId } : {}),
            max_rounds: 3,
          }),
        }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || 'Two-agent verification loop failed');
      }

      let finalPayload = null;
      await readSseStream(res, (ev) => {
        if (ev.event === 'error') {
          throw new Error(ev.detail || 'Verification stream error');
        }
        if (ev.event === 'done') {
          finalPayload = ev.result;
          return;
        }
        setLiveLoopEvents((prev) => [...prev, ev]);
        if (ev.event === 'run_done') {
          setLastRunFile(ev.entry_file || 'main.py');
          setRunResult({
            stdout: stripAnsi(ev.stdout || ''),
            stderr: stripAnsi(ev.stderr || ''),
            exit_code: ev.exit_code,
            duration_ms: ev.duration_ms || 0,
            artifacts: Array.isArray(ev.artifacts) ? ev.artifacts : [],
          });
        }
      });

      if (finalPayload) {
        const ver = finalPayload.verification || {};
        if (finalPayload.meta) setMeta(finalPayload.meta);
        if (Array.isArray(finalPayload.files)) setFiles(finalPayload.files);
        setRunResult({
          stdout: stripAnsi(ver.stdout || ''),
          stderr: stripAnsi(ver.stderr || ''),
          exit_code: ver.exit_code,
          duration_ms: ver.duration_ms || 0,
          artifacts: Array.isArray(ver.artifacts) ? ver.artifacts : [],
        });
        setLastRunFile(ver.entry_file || 'main.py');
        const nextFile = Array.isArray(finalPayload.files)
          ? finalPayload.files.includes('main.py') &&
            (!activeFile || activeFile === 'upstream_context.json')
            ? 'main.py'
            : finalPayload.files.includes(activeFile)
              ? activeFile
              : finalPayload.files[0]
          : '';
        await fetchSandboxState(nextFile || null, { forceReload: true });
      }
      await onGraphChanged?.();
    } catch (err) {
      setRunError(err.message || 'Verification loop failed.');
    } finally {
      setVerifyingLoop(false);
    }
  };

  const handleToggleTask = async (taskId) => {
    if (!taskId || togglingTaskId) return;
    setTogglingTaskId(taskId);
    try {
      const res = await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/tasks/${encodeURIComponent(
          taskId
        )}${scopeQuery ? `?${scopeQuery}` : ''}`,
        {
          method: 'PATCH',
          headers: { ...getAuthHeaders() },
        }
      );
      if (!res.ok) throw new Error('Failed to update task');
      const data = await res.json();
      setMeta((prev) => (prev ? { ...prev, tasks: data.tasks } : prev));
    } catch (err) {
      setStateError(err.message || 'Could not update task status.');
    } finally {
      setTogglingTaskId(null);
    }
  };

  const requestTweak = async (instructionText, targetPathOverride = null) => {
    let targetPath = targetPathOverride || activeFile;
    let targetCode = code;
    if (!targetPath || !instructionText.trim()) return;

    if (targetPath !== activeFile) {
      if (isDirty) {
        setTweakError(`Save or discard edits in ${activeFile} before auto-fixing ${targetPath}.`);
        return;
      }
      const loaded = await loadFile(targetPath);
      if (!loaded) return;
      targetPath = loaded.path;
      targetCode = loaded.content;
    }

    setTweaking(true);
    setTweakError('');
    setTweakNotice('');
    setTweakSuggestion(null);
    try {
      const res = await fetch(
        `${API_BASE}/workspaces/${workspaceId}/sandbox/tweak`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...getAuthHeaders(),
            ...getLLMHeaders(),
          },
          body: JSON.stringify({
            path: targetPath,
            current_code: targetCode,
            instruction: instructionText.trim(),
            last_stdout: runResult?.stdout || '',
            last_stderr: runResult?.stderr || '',
            ...(activeSandboxNodeId ? { sandbox_node_id: activeSandboxNodeId } : {}),
          }),
        }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || 'AI tweak request failed');
      }
      const data = await res.json();
      const proposedFiles = Array.isArray(data.proposed_files)
        ? data.proposed_files
        : [{ path: targetPath, content: data.proposed_code ?? '' }];
      setTweakSuggestion({
        targetPath,
        explanation: data.explanation || 'Suggested update ready for review.',
        proposed_code: data.proposed_code ?? '',
        proposed_files: proposedFiles,
        diff: data.diff || '',
      });
    } catch (err) {
      setTweakError(err.message || 'Could not generate suggestion.');
    } finally {
      setTweaking(false);
    }
  };

  const handleSuggestTweak = async (e) => {
    e.preventDefault();
    await requestTweak(tweakInstruction);
  };

  const handleApplyTweak = async () => {
    if (!tweakSuggestion) return;
    const targetPath = tweakSuggestion.targetPath || activeFile;
    if (!targetPath) return;
    setApplyingTweak(true);
    setTweakError('');
    const filesToWrite = tweakSuggestion.proposed_files?.length
      ? tweakSuggestion.proposed_files
      : [{ path: targetPath, content: tweakSuggestion.proposed_code }];

    let allOk = true;
    for (const f of filesToWrite) {
      const ok = await handleSave(f.content, f.path);
      if (!ok) {
        allOk = false;
        break;
      }
      if (f.path === activeFile) {
        setCode(f.content);
        setSavedCode(f.content);
      }
    }
    setApplyingTweak(false);
    if (allOk) {
      setTweakSuggestion(null);
      setTweakInstruction('');
      setRunError('');
      setTweakNotice(`Applied changes to ${filesToWrite.map((f) => f.path).join(', ')}`);
      setTimeout(() => setTweakNotice(''), 2500);
      await fetchSandboxState(targetPath, { forceReload: true });
    } else {
      setTweakError('Could not write all proposed files to disk.');
    }
  };

  const handleLogToGraph = async () => {
    if (!runResult || !onLogResult || loggingToGraph) return;
    const resolvedFile = lastRunFile || activeFile;
    setLoggingToGraph(true);
    setLogResultError('');
    try {
      const ok = await onLogResult({
        file: resolvedFile,
        entryFile: resolvedFile,
        stdout: runResult.stdout,
        stderr: runResult.stderr,
        exitCode: runResult.exit_code,
        exit_code: runResult.exit_code,
        duration_ms: runResult.duration_ms,
        paperTitle: meta?.paper_title || '',
        sandboxNodeId: activeSandboxNodeId || '',
      });
      if (ok === false) {
        setLogResultError('Failed to log result node to graph.');
      } else {
        setLoggedSuccess(true);
      }
    } catch (err) {
      setLogResultError(err?.message || 'Failed to log result node to graph.');
    } finally {
      setLoggingToGraph(false);
    }
  };

  const completedTasksCount = useMemo(() => {
    if (!meta?.tasks) return 0;
    return meta.tasks.filter((t) => t.completed).length;
  }, [meta]);

  const hasSandbox = Boolean(meta) || files.length > 0;
  const missingDeps = dependencies?.missing || [];
  const hasReqs = Boolean(dependencies?.has_requirements);
  const visibleArtifacts = useMemo(() => {
    const runArts = Array.isArray(runResult?.artifacts) ? runResult.artifacts : [];
    return Array.from(new Set([...runArts, ...artifacts]));
  }, [runResult?.artifacts, artifacts]);

  const runTargetFile = resolveRunEntryFile();
  const hasStderrOutput = Boolean((runResult?.stderr || '').trim());
  const canAutoFix = Boolean(
    runResult &&
      ((runResult.exit_code !== null && runResult.exit_code !== undefined && runResult.exit_code !== 0) ||
        hasStderrOutput)
  );

  return (
    <div
      className="rg-sandbox-overlay"
      role="dialog"
      aria-modal="true"
      aria-label="Research Coding Sandbox"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <div className="rg-sandbox-modal" onMouseDown={(e) => e.stopPropagation()}>
        <header className="rg-sandbox-topbar">
          <div className="rg-sandbox-topbar-left">
            <div className="rg-sandbox-brand">
              <FileCode size={16} aria-hidden="true" style={{ color: 'var(--accent-primary)', flexShrink: 0 }} />
              <span className="rg-sandbox-title" title={activeSandboxTitle || 'Research Sandbox'}>
                {activeSandboxTitle ? `Sandbox · ${activeSandboxTitle}` : 'Research Sandbox'}
              </span>
            </div>

            {usage && (
              <span
                className="rg-sandbox-usage-pill"
                title={`Storage: ${formatBytes(usage.disk_bytes)} / ${formatBytes(usage.disk_quota_bytes)}`}
              >
                <span>{usage.runs_today}/{usage.daily_run_quota} runs</span>
                <span>·</span>
                <span>{formatBytes(usage.disk_bytes)}</span>
              </span>
            )}
          </div>

          <div className="rg-sandbox-topbar-actions">
            {hasSandbox && (
              <>
                <button
                  type="button"
                  className="rg-sandbox-btn rg-sandbox-btn-secondary"
                  onClick={handleDownloadZip}
                  disabled={downloadingZip || files.length === 0}
                  title="Download sandbox repository as ZIP"
                >
                  {downloadingZip ? <Loader2 size={14} className="rg-spin" /> : <Download size={14} />}
                  <span>Export .zip</span>
                </button>

                <button
                  type="button"
                  className="rg-sandbox-btn rg-sandbox-btn-secondary"
                  onClick={() => handleSave()}
                  disabled={!activeFile || saving || !isDirty}
                  title="Save active file (Ctrl+S)"
                >
                  {saving ? <Loader2 size={14} className="rg-spin" /> : <Save size={14} />}
                  <span>{saving ? 'Saving…' : saveNotice || 'Save'}</span>
                </button>

                {running ? (
                  <button
                    type="button"
                    className="rg-sandbox-btn rg-sandbox-btn-secondary"
                    style={{ color: 'var(--status-danger)', borderColor: 'var(--status-danger-border)' }}
                    onClick={handleStopRun}
                    title="Stop running script"
                  >
                    <Square size={12} fill="currentColor" />
                    <span>Stop</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    className="rg-sandbox-btn rg-sandbox-btn-primary"
                    onClick={handleRunFile}
                    disabled={!runTargetFile || verifyingLoop}
                    title={`Stream execution of ${runTargetFile || 'main.py'}`}
                  >
                    <Play size={14} />
                    <span>Run File</span>
                  </button>
                )}

                <button
                  type="button"
                  className="rg-sandbox-btn rg-sandbox-btn-secondary"
                  onClick={handleVerifyLoop}
                  disabled={!hasSandbox || verifyingLoop || running}
                  title="Run Experiment Agent <-> Logical Verifier Bot check & auto-fix loop"
                >
                  {verifyingLoop ? <Loader2 size={14} className="rg-spin" /> : <ShieldCheck size={14} />}
                  <span>{verifyingLoop ? 'Verifying…' : 'Verify & Fix Loop'}</span>
                </button>
              </>
            )}

            <button
              type="button"
              className="rg-sandbox-icon-btn"
              onClick={() => onClose?.()}
              aria-label="Close Research Sandbox"
              title="Close Sandbox"
            >
              <X size={16} />
            </button>
          </div>
        </header>

        {loadingState ? (
          <div className="rg-sandbox-center-state">
            <Loader2 size={24} className="rg-spin" />
            <p className="rg-sandbox-muted">Loading workspace sandbox…</p>
          </div>
        ) : stateError && !hasSandbox ? (
          <div className="rg-sandbox-center-state">
            <div className="rg-sandbox-empty-card">
              <div className="rg-sandbox-error-banner" role="alert">
                <AlertCircle size={16} />
                <span>{stateError}</span>
              </div>
              <button
                type="button"
                className="rg-sandbox-btn rg-sandbox-btn-secondary"
                onClick={() => fetchSandboxState()}
              >
                Retry
              </button>
            </div>
          </div>
        ) : !hasSandbox ? (
          <div className="rg-sandbox-center-state">
            <form className="rg-sandbox-empty-card" onSubmit={handleScaffold}>
              <div className="rg-sandbox-empty-header">
                <span className="rg-sandbox-mono-eyebrow">EXPERIMENT SCAFFOLD</span>
                <h2 className="rg-sandbox-empty-title">Initialize a Paper Coding Sandbox</h2>
                <p className="rg-sandbox-empty-desc">
                  Select a paper node from your research graph or paste an abstract to
                  generate starter Python code, reproduction tasks, and curated references.
                </p>
              </div>

              {normalizedPapers.length > 0 && (
                <div className="rg-sandbox-field">
                  <label htmlFor="sandbox-paper-select" className="rg-sandbox-label">
                    Paper Node from Graph
                  </label>
                  <select
                    id="sandbox-paper-select"
                    className="rg-sandbox-input"
                    value={selectedNodeId}
                    onChange={(e) => {
                      const val = e.target.value;
                      setSelectedNodeId(val);
                      const found = normalizedPapers.find((p) => String(p.id) === val);
                      if (found) {
                        setPaperTitleInput(found.title);
                        setPaperContentInput(found.content);
                      }
                    }}
                  >
                    {normalizedPapers.map((paper) => (
                      <option key={paper.id} value={String(paper.id)}>
                        {paper.title}
                      </option>
                    ))}
                    <option value="">Custom paper / manual entry</option>
                  </select>
                </div>
              )}

              <div className="rg-sandbox-field">
                <label htmlFor="sandbox-paper-title" className="rg-sandbox-label">
                  Paper Title
                </label>
                <input
                  id="sandbox-paper-title"
                  type="text"
                  className="rg-sandbox-input"
                  placeholder="e.g., Attention Is All You Need"
                  value={paperTitleInput}
                  onChange={(e) => setPaperTitleInput(e.target.value)}
                  required
                />
              </div>

              <div className="rg-sandbox-field">
                <label htmlFor="sandbox-paper-content" className="rg-sandbox-label">
                  Abstract / Key Mechanism Notes
                </label>
                <textarea
                  id="sandbox-paper-content"
                  className="rg-sandbox-textarea"
                  rows={5}
                  placeholder="Paste the abstract, equations, or method summary to guide the starter codebase…"
                  value={paperContentInput}
                  onChange={(e) => setPaperContentInput(e.target.value)}
                />
              </div>

              {scaffoldError && (
                <div className="rg-sandbox-error-banner" role="alert">
                  <AlertCircle size={15} />
                  <span>{scaffoldError}</span>
                </div>
              )}

              <div className="rg-sandbox-empty-actions">
                <button
                  type="submit"
                  className="rg-sandbox-btn rg-sandbox-btn-primary rg-sandbox-btn-lg"
                  disabled={scaffolding}
                >
                  {scaffolding ? (
                    <>
                      <Loader2 size={15} className="rg-spin" />
                      <span>Generating Project &amp; Tasks…</span>
                    </>
                  ) : (
                    <>
                      <Sparkles size={15} />
                      <span>Generate Coding Sandbox</span>
                    </>
                  )}
                </button>
              </div>
            </form>
          </div>
        ) : (
          <div className="rg-sandbox-grid">
            {/* Left Sidebar */}
            <aside className="rg-sandbox-sidebar">
              <div className="rg-sandbox-tabs" role="tablist" aria-label="Sandbox navigation">
                <button
                  type="button"
                  role="tab"
                  aria-selected={sidebarTab === 'files'}
                  className={`rg-sandbox-tab ${sidebarTab === 'files' ? 'is-active' : ''}`}
                  onClick={() => setSidebarTab('files')}
                >
                  <FileText size={12} />
                  <span>Files</span>
                  <span className="rg-sandbox-count">{files.length}</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={sidebarTab === 'tasks'}
                  className={`rg-sandbox-tab ${sidebarTab === 'tasks' ? 'is-active' : ''}`}
                  onClick={() => setSidebarTab('tasks')}
                >
                  <ListChecks size={12} />
                  <span>Tasks</span>
                  {meta?.tasks?.length > 0 && (
                    <span className="rg-sandbox-count">
                      {completedTasksCount}/{meta.tasks.length}
                    </span>
                  )}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={sidebarTab === 'dialogue'}
                  className={`rg-sandbox-tab ${sidebarTab === 'dialogue' ? 'is-active' : ''}`}
                  onClick={() => setSidebarTab('dialogue')}
                >
                  <ShieldCheck size={12} />
                  <span>Loop</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={sidebarTab === 'runs'}
                  className={`rg-sandbox-tab ${sidebarTab === 'runs' ? 'is-active' : ''}`}
                  onClick={() => setSidebarTab('runs')}
                >
                  <History size={12} />
                  <span>Runs</span>
                  {runs.length > 0 && <span className="rg-sandbox-count">{runs.length}</span>}
                </button>
              </div>

              {sidebarTab === 'files' ? (
                <div className="rg-sandbox-sidebar-body">
                  <div className="rg-sandbox-section-head">
                    <span className="rg-sandbox-mono-label">PROJECT FILES</span>
                    <div style={{ display: 'inline-flex', gap: '4px' }}>
                      <input
                        ref={uploadInputRef}
                        type="file"
                        style={{ display: 'none' }}
                        accept=".csv,.json,.txt,.md,.py,.tsv,.yaml,.yml"
                        onChange={handleUploadFile}
                      />
                      <button
                        type="button"
                        className="rg-sandbox-mini-btn"
                        disabled={uploadingFile}
                        onClick={() => uploadInputRef.current?.click()}
                        title="Upload dataset or helper file"
                      >
                        {uploadingFile ? <Loader2 size={12} className="rg-spin" /> : <Upload size={12} />}
                      </button>
                      <button
                        type="button"
                        className="rg-sandbox-mini-btn"
                        onClick={() => {
                          setCreatingFile((v) => !v);
                          setNewFileError('');
                        }}
                      >
                        <Plus size={12} />
                        <span>New</span>
                      </button>
                    </div>
                  </div>

                  {creatingFile && (
                    <form className="rg-sandbox-newfile-form" onSubmit={handleCreateFile}>
                      <input
                        ref={newFileInputRef}
                        type="text"
                        className="rg-sandbox-input rg-sandbox-input-sm"
                        placeholder="e.g., model.py"
                        value={newFileName}
                        onChange={(e) => setNewFileName(e.target.value)}
                        disabled={creatingFileBusy}
                      />
                      <div className="rg-sandbox-newfile-actions">
                        <button
                          type="submit"
                          className="rg-sandbox-btn rg-sandbox-btn-primary rg-sandbox-btn-xs"
                          disabled={creatingFileBusy}
                        >
                          {creatingFileBusy ? 'Adding…' : 'Create'}
                        </button>
                        <button
                          type="button"
                          className="rg-sandbox-btn rg-sandbox-btn-secondary rg-sandbox-btn-xs"
                          onClick={() => {
                            setCreatingFile(false);
                            setNewFileName('');
                            setNewFileError('');
                          }}
                        >
                          Cancel
                        </button>
                      </div>
                      {newFileError && <p className="rg-sandbox-inline-error">{newFileError}</p>}
                    </form>
                  )}

                  <ul className="rg-sandbox-file-list">
                    {files.map((filePath) => {
                      const selected = filePath === activeFile;
                      const isProtected = filePath === 'upstream_context.json';
                      if (renamingFile === filePath) {
                        return (
                          <li key={filePath}>
                            <form className="rg-sandbox-newfile-form" onSubmit={handleSubmitRename}>
                              <input
                                type="text"
                                className="rg-sandbox-input rg-sandbox-input-sm"
                                value={renameTarget}
                                onChange={(e) => setRenameTarget(e.target.value)}
                                autoFocus
                              />
                              <div className="rg-sandbox-newfile-actions">
                                <button type="submit" className="rg-sandbox-btn rg-sandbox-btn-primary rg-sandbox-btn-xs">
                                  Save
                                </button>
                                <button
                                  type="button"
                                  className="rg-sandbox-btn rg-sandbox-btn-secondary rg-sandbox-btn-xs"
                                  onClick={() => setRenamingFile(null)}
                                >
                                  Cancel
                                </button>
                              </div>
                            </form>
                          </li>
                        );
                      }
                      return (
                        <li key={filePath} className="rg-sandbox-file-row">
                          <button
                            type="button"
                            className={`rg-sandbox-file-item ${selected ? 'is-selected' : ''}`}
                            onClick={() => handleSelectFile(filePath)}
                          >
                            <FileCode size={14} className="rg-sandbox-file-icon" />
                            <span className="rg-sandbox-file-name">{filePath}</span>
                            {selected && isDirty && (
                              <span className="rg-sandbox-dirty-dot" title="Unsaved" />
                            )}
                          </button>
                          {!isProtected && (
                            <div className="rg-sandbox-file-row-actions">
                              <button
                                type="button"
                                className="rg-sandbox-file-icon-btn"
                                title={`Rename ${filePath}`}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setRenamingFile(filePath);
                                  setRenameTarget(filePath);
                                }}
                              >
                                <Pencil size={12} />
                              </button>
                              <button
                                type="button"
                                className="rg-sandbox-file-icon-btn is-danger"
                                title={`Delete ${filePath}`}
                                onClick={(e) => handleDeleteFile(e, filePath)}
                              >
                                <Trash2 size={12} />
                              </button>
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>

                  {hasReqs && (
                    <div className="rg-sandbox-deps-box">
                      <div className="rg-sandbox-deps-row">
                        <span className="rg-sandbox-deps-label">
                          <Package size={13} />
                          <span>requirements.txt</span>
                        </span>
                        <span
                          className={`rg-sandbox-status-pill ${
                            missingDeps.length === 0 ? 'is-ok' : 'is-warn'
                          }`}
                        >
                          {missingDeps.length === 0 ? 'installed' : 'missing'}
                        </span>
                      </div>
                      {missingDeps.length > 0 && (
                        <>
                          <p className="rg-sandbox-deps-missing">
                            Missing: {missingDeps.join(', ')}
                          </p>
                          <button
                            type="button"
                            className="rg-sandbox-btn rg-sandbox-btn-secondary rg-sandbox-btn-xs"
                            style={{ marginTop: '6px', width: '100%' }}
                            disabled={installingDeps}
                            onClick={handleInstallDependencies}
                          >
                            {installingDeps ? 'Installing into .venv…' : 'Install Dependencies'}
                          </button>
                        </>
                      )}
                      {depsError && (
                        <p className="rg-sandbox-inline-error" role="alert" style={{ marginTop: '4px' }}>
                          {depsError}
                        </p>
                      )}
                      {depsNotice && !depsError && (
                        <p className="rg-sandbox-saved-tag" style={{ margin: '4px 0 0' }}>
                          {depsNotice}
                        </p>
                      )}
                    </div>
                  )}
                </div>
              ) : sidebarTab === 'tasks' ? (
                <div className="rg-sandbox-sidebar-body">
                  {meta?.paper_title && (
                    <div className="rg-sandbox-paper-brief">
                      <div className="rg-sandbox-paper-brief-title">{meta.paper_title}</div>
                      {meta.summary && (
                        <p className="rg-sandbox-paper-brief-summary">{meta.summary}</p>
                      )}
                    </div>
                  )}

                  <div className="rg-sandbox-section-head">
                    <span className="rg-sandbox-mono-label">REPRODUCTION TASKS</span>
                  </div>

                  {meta?.tasks?.length ? (
                    <ul className="rg-sandbox-task-list">
                      {meta.tasks.map((task) => (
                        <li
                          key={task.id}
                          className={`rg-sandbox-task-card ${task.completed ? 'is-done' : ''}`}
                        >
                          <button
                            type="button"
                            className="rg-sandbox-task-check"
                            onClick={() => handleToggleTask(task.id)}
                            disabled={togglingTaskId === task.id}
                            aria-label={`Mark "${task.title}" as ${
                              task.completed ? 'incomplete' : 'complete'
                            }`}
                          >
                            {task.completed ? <Check size={12} /> : null}
                          </button>
                          <div className="rg-sandbox-task-content">
                            <div className="rg-sandbox-task-title">{task.title}</div>
                            {task.description && (
                              <p className="rg-sandbox-task-desc">{task.description}</p>
                            )}
                            {task.target_file && (
                              <button
                                type="button"
                                className="rg-sandbox-target-pill"
                                onClick={() => handleSelectFile(task.target_file)}
                              >
                                {task.target_file}
                              </button>
                            )}
                          </div>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="rg-sandbox-muted-sm">No reproduction tasks recorded yet.</p>
                  )}

                  <div className="rg-sandbox-section-head rg-sandbox-section-spacer">
                    <span className="rg-sandbox-mono-label">
                      <BookOpen size={12} />
                      <span>REFERENCES</span>
                    </span>
                  </div>

                  {meta?.references?.length ? (
                    <ul className="rg-sandbox-ref-list">
                      {meta.references.map((ref, idx) => (
                        <li key={idx} className="rg-sandbox-ref-card">
                          <div className="rg-sandbox-ref-title">{ref.title}</div>
                          {ref.url && (
                            <a
                              href={ref.url}
                              target="_blank"
                              rel="noreferrer"
                              style={{
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: '4px',
                                fontSize: '11px',
                                color: '#2563EB',
                                marginTop: '3px',
                                wordBreak: 'break-all',
                              }}
                            >
                              <ExternalLink size={10} />
                              <span>{ref.url}</span>
                            </a>
                          )}
                          {ref.relevance && <p className="rg-sandbox-ref-desc">{ref.relevance}</p>}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="rg-sandbox-muted-sm">No references listed for this sandbox.</p>
                  )}
                </div>
              ) : sidebarTab === 'dialogue' ? (
                <div className="rg-sandbox-sidebar-body">
                  <div className="rg-sandbox-section-head">
                    <span className="rg-sandbox-mono-label">
                      <ShieldCheck size={12} />
                      <span>LOGICAL VERIFIER BOT</span>
                    </span>
                    {meta?.verification?.verdict && (
                      <span
                        className={`rg-sandbox-status-pill ${
                          meta.verification.verdict === 'PASS' ? 'is-ok' : 'is-warn'
                        }`}
                      >
                        {meta.verification.verdict}
                      </span>
                    )}
                  </div>

                  {verifyingLoop && (
                    <div className="rg-sandbox-paper-brief" style={{ borderColor: 'var(--accent-primary)' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontWeight: 600 }}>
                        <Loader2 size={13} className="rg-spin" />
                        <span>Live Agent Verification Running…</span>
                      </div>
                      {liveLoopEvents.map((ev, i) => (
                        <div key={i} style={{ fontSize: '11px', marginTop: '4px', color: 'var(--text-secondary)' }}>
                          {ev.event === 'round_start' && `• Round ${ev.round}: Running ${ev.entry_file}`}
                          {ev.event === 'run_done' && `• Executed (exit ${ev.exit_code}, ${ev.duration_ms}ms)`}
                          {ev.event === 'verifier_done' && `• Verifier Round ${ev.round}: ${ev.verdict}`}
                          {ev.event === 'patch_applied' && `• Builder patched: ${(ev.patched_files || []).join(', ')}`}
                        </div>
                      ))}
                    </div>
                  )}

                  {meta?.verification?.verifier_reasoning ? (
                    <div className="rg-sandbox-paper-brief" style={{ marginBottom: '6px' }}>
                      <p className="rg-sandbox-paper-brief-summary">{meta.verification.verifier_reasoning}</p>
                      {Array.isArray(meta.verification.checks) && meta.verification.checks.length > 0 && (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '5px', marginTop: '8px' }}>
                          {meta.verification.checks.map((chk, idx) => (
                            <div
                              key={idx}
                              style={{
                                fontSize: '11.5px',
                                display: 'flex',
                                alignItems: 'flex-start',
                                gap: '6px',
                                color: chk.passed ? 'var(--status-idle)' : 'var(--status-danger)',
                              }}
                            >
                              {chk.passed ? (
                                <Check size={12} style={{ flexShrink: 0, marginTop: '2px' }} />
                              ) : (
                                <AlertCircle size={12} style={{ flexShrink: 0, marginTop: '2px' }} />
                              )}
                              <span>
                                <strong>{chk.name}:</strong> {chk.detail}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ) : !verifyingLoop ? (
                    <p className="rg-sandbox-muted-sm" style={{ marginBottom: '6px' }}>
                      Click <strong>Verify &amp; Fix Loop</strong> above to have Agent 2 inspect logic &amp; metrics and guide Agent 1 fixes.
                    </p>
                  ) : null}

                  <div className="rg-sandbox-section-head">
                    <span className="rg-sandbox-mono-label">BUILDER ↔ VERIFIER DIALOGUE</span>
                  </div>
                  {Array.isArray(meta?.verification?.dialogue) && meta.verification.dialogue.length > 0 ? (
                    <ul className="rg-sandbox-ref-list">
                      {meta.verification.dialogue.map((turn, idx) => (
                        <li key={idx} className="rg-sandbox-ref-card">
                          <div className="rg-sandbox-ref-title" style={{ display: 'flex', justifyContent: 'space-between', gap: '6px' }}>
                            <span>R{turn.round} · {turn.agent_name}</span>
                            {turn.verdict && (
                              <span style={{ fontSize: '10.5px', fontWeight: 700 }}>{turn.verdict}</span>
                            )}
                          </div>
                          <p className="rg-sandbox-ref-desc">{turn.message}</p>
                          {turn.fix_instructions && (
                            <p className="rg-sandbox-ref-desc" style={{ marginTop: '4px', opacity: 0.9 }}>
                              <strong>Fix requested:</strong> {turn.fix_instructions}
                            </p>
                          )}
                          {Array.isArray(turn.diffs) &&
                            turn.diffs.map((d, di) =>
                              d.diff ? (
                                <div key={di} style={{ marginTop: '6px' }}>
                                  <UnifiedDiffViewer patchText={d.diff} filename={d.path} />
                                </div>
                              ) : null
                            )}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="rg-sandbox-muted-sm">No verification rounds recorded yet.</p>
                  )}
                </div>
              ) : (
                <div className="rg-sandbox-sidebar-body">
                  <div className="rg-sandbox-section-head">
                    <span className="rg-sandbox-mono-label">RUN HISTORY &amp; METRICS</span>
                  </div>
                  {runs.length === 0 ? (
                    <p className="rg-sandbox-muted-sm">No execution runs recorded yet.</p>
                  ) : (
                    <ul className="rg-sandbox-ref-list">
                      {runs.map((run) => {
                        const metricEntries = Object.entries(run.metrics || {}).slice(0, 4);
                        return (
                          <li key={run.id}>
                            <button
                              type="button"
                              className="rg-sandbox-run-card"
                              onClick={() => {
                                setRunError('');
                                setLoggedSuccess(false);
                                setLogResultError('');
                                setRunResult({
                                  stdout: run.stdout || '',
                                  stderr: run.stderr || '',
                                  exit_code: run.exit_code,
                                  duration_ms: run.duration_ms || 0,
                                  artifacts: run.artifacts || [],
                                });
                                setLastRunFile(run.entry_file || 'main.py');
                              }}
                            >
                              <div className="rg-sandbox-deps-row">
                                <span className="rg-sandbox-terminal-file">{run.entry_file}</span>
                                <span
                                  className={`rg-sandbox-exit-pill ${
                                    run.exit_code === 0 ? 'is-pass' : 'is-fail'
                                  }`}
                                >
                                  exit {run.exit_code ?? '?'} · {run.duration_ms}ms
                                </span>
                              </div>
                              {run.verdict && (
                                <div style={{ fontSize: '11px', color: 'var(--text-secondary)' }}>
                                  Verifier: <strong>{run.verdict}</strong> ({run.rounds || 1} round)
                                </div>
                              )}
                              {metricEntries.length > 0 && (
                                <div className="rg-sandbox-metrics-row">
                                  {metricEntries.map(([mk, mv]) => (
                                    <span key={mk} className="rg-sandbox-metric-chip">
                                      {mk}: {typeof mv === 'number' ? Number(mv.toFixed(4)) : String(mv)}
                                    </span>
                                  ))}
                                </div>
                              )}
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              )}
            </aside>

            {/* Center Pane: File Tabs + CodeMirror Editor + Streaming Terminal + Artifacts */}
            <main className="rg-sandbox-center">
              {openTabs.length > 0 && (
                <div className="rg-sandbox-file-tabs" role="tablist" aria-label="Open files">
                  {openTabs.map((tabPath) => {
                    const isTabActive = tabPath === activeFile;
                    return (
                      <div
                        key={tabPath}
                        role="tab"
                        aria-selected={isTabActive}
                        className={`rg-sandbox-file-tab ${isTabActive ? 'is-active' : ''}`}
                        onClick={() => handleSelectFile(tabPath)}
                      >
                        <span>{tabPath}</span>
                        {isTabActive && isDirty && (
                          <span className="rg-sandbox-dirty-dot" title="Unsaved changes" />
                        )}
                        <span
                          role="button"
                          tabIndex={0}
                          className="rg-sandbox-file-tab-close"
                          aria-label={`Close ${tabPath}`}
                          onClick={(e) => handleCloseTab(e, tabPath)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') handleCloseTab(e, tabPath);
                          }}
                        >
                          <X size={11} />
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}

              {pendingSwitchFile && (
                <div className="rg-sandbox-unsaved-banner" role="alert">
                  <span>
                    Unsaved edits in <code>{activeFile}</code> before opening <code>{pendingSwitchFile}</code>.
                  </span>
                  <div className="rg-sandbox-unsaved-actions">
                    <button
                      type="button"
                      className="rg-sandbox-btn rg-sandbox-btn-primary rg-sandbox-btn-xs"
                      onClick={() => handleConfirmSwitch(true)}
                    >
                      Save &amp; Switch
                    </button>
                    <button
                      type="button"
                      className="rg-sandbox-btn rg-sandbox-btn-secondary rg-sandbox-btn-xs"
                      onClick={() => handleConfirmSwitch(false)}
                    >
                      Discard
                    </button>
                    <button
                      type="button"
                      className="rg-sandbox-btn rg-sandbox-btn-secondary rg-sandbox-btn-xs"
                      onClick={() => setPendingSwitchFile(null)}
                    >
                      Stay
                    </button>
                  </div>
                </div>
              )}

              {(fileError || stateError) && (
                <div className="rg-sandbox-inline-alert" role="alert">
                  <AlertCircle size={14} style={{ flexShrink: 0 }} />
                  <span style={{ flex: 1 }}>{fileError || stateError}</span>
                  <button
                    type="button"
                    className="rg-sandbox-file-icon-btn"
                    aria-label="Dismiss error"
                    onClick={() => {
                      setFileError('');
                      setStateError('');
                    }}
                  >
                    <X size={12} />
                  </button>
                </div>
              )}

              <section className="rg-sandbox-editor-pane">
                {loadingFile ? (
                  <div className="rg-sandbox-editor-loading">
                    <Loader2 size={18} className="rg-spin" />
                    <span>Loading {activeFile}…</span>
                  </div>
                ) : !activeFile ? (
                  <div className="rg-sandbox-editor-loading">
                    <span>Select a file from the left sidebar to begin editing.</span>
                  </div>
                ) : (
                  <CodeMirrorEditor
                    value={code}
                    filename={activeFile}
                    theme={theme}
                    onChange={setCode}
                    onSave={() => handleSave()}
                  />
                )}
              </section>

              <section className="rg-sandbox-terminal-pane">
                <div className="rg-sandbox-terminal-head">
                  <div className="rg-sandbox-terminal-meta">
                    <Terminal size={14} />
                    <span className="rg-sandbox-mono-label">OUTPUT</span>
                    {lastRunFile && <span className="rg-sandbox-terminal-file">{lastRunFile}</span>}
                    {runResult && runResult.exit_code !== null && runResult.exit_code !== undefined && (
                      <>
                        <span
                          className={`rg-sandbox-exit-pill ${
                            runResult.exit_code === 0 ? 'is-pass' : 'is-fail'
                          }`}
                        >
                          exit {runResult.exit_code}
                        </span>
                        <span className="rg-sandbox-duration">{runResult.duration_ms}ms</span>
                      </>
                    )}
                    {running && (
                      <span className="rg-sandbox-duration">streaming live…</span>
                    )}
                  </div>

                  <div className="rg-sandbox-terminal-head-actions">
                    {running ? (
                      <button
                        type="button"
                        className="rg-sandbox-btn rg-sandbox-btn-secondary rg-sandbox-btn-xs"
                        style={{ color: 'var(--status-danger)', borderColor: 'var(--status-danger-border)' }}
                        onClick={handleStopRun}
                        title="Stop running script"
                      >
                        <Square size={11} fill="currentColor" />
                        <span>Stop</span>
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="rg-sandbox-btn rg-sandbox-btn-primary rg-sandbox-btn-xs"
                        onClick={handleRunFile}
                        disabled={!runTargetFile || verifyingLoop}
                        title={`Run ${runTargetFile || 'main.py'}`}
                      >
                        <Play size={11} />
                        <span>Run File</span>
                      </button>
                    )}

                    <button
                      type="button"
                      className="rg-sandbox-btn rg-sandbox-btn-secondary rg-sandbox-btn-xs"
                      onClick={handleClearTerminal}
                      disabled={running || (!runResult && !runError)}
                      title="Clear terminal output"
                    >
                      <span>Clear</span>
                    </button>

                    {runResult && runResult.exit_code !== null && runResult.exit_code !== undefined && (
                      <>
                        {canAutoFix && (
                          <button
                            type="button"
                            className="rg-sandbox-btn rg-sandbox-btn-primary rg-sandbox-btn-xs"
                            disabled={tweaking || running}
                            onClick={() => {
                              const fixTarget =
                                lastRunFile && files.includes(lastRunFile)
                                  ? lastRunFile
                                  : runTargetFile || activeFile;
                              requestTweak(
                                `Fix the error in ${fixTarget} shown in the stderr traceback so the script runs cleanly.`,
                                fixTarget
                              );
                            }}
                          >
                            <Wrench size={12} />
                            <span>{tweaking ? 'Diagnosing…' : 'Auto-Fix Error'}</span>
                          </button>
                        )}
                        <button
                          type="button"
                          className="rg-sandbox-btn rg-sandbox-btn-secondary rg-sandbox-btn-xs"
                          onClick={handleLogToGraph}
                          disabled={!onLogResult || loggingToGraph || loggedSuccess}
                        >
                          {loggingToGraph ? (
                            <Loader2 size={12} className="rg-spin" />
                          ) : loggedSuccess ? (
                            <Check size={12} />
                          ) : (
                            <ArrowUpRight size={13} />
                          )}
                          <span>
                            {loggingToGraph
                              ? 'Logging…'
                              : loggedSuccess
                                ? 'Logged to Graph'
                                : 'Log Result to Graph'}
                          </span>
                        </button>
                      </>
                    )}
                  </div>
                </div>

                {logResultError && (
                  <div className="rg-sandbox-inline-alert" role="alert">
                    <AlertCircle size={13} />
                    <span>{logResultError}</span>
                  </div>
                )}

                <div ref={terminalBodyRef} className="rg-sandbox-terminal-body">
                  {runError ? (
                    <pre className="rg-sandbox-stderr">{runError}</pre>
                  ) : !runResult ? (
                    <div className="rg-sandbox-terminal-placeholder">
                      Click <strong>Run File</strong> to stream live execution inside an isolated sandbox.
                    </div>
                  ) : (
                    <>
                      {runResult.stdout && <pre className="rg-sandbox-stdout">{runResult.stdout}</pre>}
                      {runResult.stderr && <pre className="rg-sandbox-stderr">{runResult.stderr}</pre>}
                      {!runResult.stdout && !runResult.stderr && !running && (
                        <div className="rg-sandbox-terminal-placeholder">
                          Process finished with exit code {runResult.exit_code} (no output).
                        </div>
                      )}
                      {visibleArtifacts.length > 0 && (
                        <div className="rg-sandbox-artifact-grid">
                          {visibleArtifacts.map((artPath) => (
                            <div key={artPath} className="rg-sandbox-artifact-card">
                              <div className="rg-sandbox-mono-label">
                                <ImageIcon size={11} />
                                <span>{artPath}</span>
                              </div>
                              {artifactUrls[artPath] && <img src={artifactUrls[artPath]} alt={artPath} />}
                            </div>
                          ))}
                        </div>
                      )}
                    </>
                  )}
                </div>
              </section>
            </main>

            {/* Right Panel: Human-in-the-Loop AI Tweak Assistant with Unified Diff */}
            <aside className="rg-sandbox-assistant">
              <div className="rg-sandbox-assistant-head">
                <div className="rg-sandbox-assistant-title-row">
                  <Sparkles size={15} />
                  <h2>AI Code Assistant</h2>
                </div>
                <p className="rg-sandbox-assistant-sub">
                  Suggest targeted edits for <code>{activeFile || 'the active file'}</code> and inspect the line diff before applying.
                </p>
              </div>

              <form className="rg-sandbox-tweak-form" onSubmit={handleSuggestTweak}>
                <textarea
                  className="rg-sandbox-textarea rg-sandbox-tweak-input"
                  rows={4}
                  placeholder="Ask AI to tweak this file (e.g., 'Save a loss curve plot to loss.png' or 'Switch to AdamW')..."
                  value={tweakInstruction}
                  onChange={(e) => setTweakInstruction(e.target.value)}
                  disabled={!activeFile || tweaking}
                />
                <button
                  type="submit"
                  className="rg-sandbox-btn rg-sandbox-btn-primary rg-sandbox-btn-block"
                  disabled={!activeFile || !tweakInstruction.trim() || tweaking}
                >
                  {tweaking ? (
                    <>
                      <Loader2 size={14} className="rg-spin" />
                      <span>Drafting Tweak…</span>
                    </>
                  ) : (
                    <>
                      <Sparkles size={14} />
                      <span>Suggest Tweak</span>
                    </>
                  )}
                </button>
              </form>

              {tweakError && (
                <div className="rg-sandbox-error-banner" role="alert">
                  <AlertCircle size={14} style={{ flexShrink: 0 }} />
                  <span>{tweakError}</span>
                </div>
              )}

              {tweakNotice && !tweakError && (
                <div className="rg-sandbox-saved-tag" role="status">
                  {tweakNotice}
                </div>
              )}

              <div className="rg-sandbox-tweak-preview-area">
                {tweakSuggestion ? (
                  <div className="rg-sandbox-proposal-card">
                    <div className="rg-sandbox-proposal-label">
                      PROPOSED DIFF
                      {tweakSuggestion.proposed_files?.length > 1
                        ? ` (${tweakSuggestion.proposed_files.length} FILES)`
                        : ''}
                    </div>
                    <p className="rg-sandbox-proposal-exp">{tweakSuggestion.explanation}</p>

                    {(tweakSuggestion.proposed_code || tweakSuggestion.proposed_files?.length > 0) && (
                      <>
                        <UnifiedDiffViewer
                          before={code}
                          after={tweakSuggestion.proposed_code}
                          patchText={tweakSuggestion.diff}
                          filename={tweakSuggestion.targetPath || activeFile}
                        />

                        {tweakSuggestion.proposed_files
                          ?.filter((pf) => pf.path !== (tweakSuggestion.targetPath || activeFile))
                          .map((pf) => (
                            <UnifiedDiffViewer
                              key={pf.path}
                              before=""
                              after={pf.content}
                              filename={pf.path}
                            />
                          ))}
                      </>
                    )}

                    <div className="rg-sandbox-proposal-actions">
                      <button
                        type="button"
                        className="rg-sandbox-btn rg-sandbox-btn-primary rg-sandbox-btn-sm"
                        onClick={handleApplyTweak}
                        disabled={
                          applyingTweak ||
                          (!tweakSuggestion.proposed_code && !(tweakSuggestion.proposed_files?.length > 0))
                        }
                      >
                        {applyingTweak ? <Loader2 size={13} className="rg-spin" /> : <Check size={13} />}
                        <span>{applyingTweak ? 'Applying…' : 'Apply to Editor'}</span>
                      </button>
                      <button
                        type="button"
                        className="rg-sandbox-btn rg-sandbox-btn-secondary rg-sandbox-btn-sm"
                        onClick={() => setTweakSuggestion(null)}
                        disabled={applyingTweak}
                      >
                        Discard
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="rg-sandbox-assistant-empty">
                    <p>
                      Human-in-the-loop mode: AI never overwrites your code automatically.
                      Every proposed change renders as a clean line diff for inspection first.
                    </p>
                  </div>
                )}
              </div>
            </aside>
          </div>
        )}
      </div>
    </div>
  );
}
