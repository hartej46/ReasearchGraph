import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { Link, useParams } from 'react-router-dom';
import {
  ReactFlow,
  Background,
  BackgroundVariant,
  MarkerType,
  MiniMap,
  addEdge,
} from '@xyflow/react';
import {
  FileText,
  HelpCircle,
  StickyNote,
  Sparkles,
  GitBranch,
  Download,
  LayoutGrid,
  RotateCcw,
  Search,
  Moon,
  Sun,
  ArrowLeft,
  Cpu,
  X,
  Check,
  CheckCircle2,
  Star,
  AlertCircle,
  Bot,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Eye,
  FolderPlus,
  Hand,
  List,
  MessageSquare,
  Mic,
  MicOff,
  Minus,
  MoreHorizontal,
  MousePointer2,
  Plus,
  Square,
  Tag,
  ThumbsDown,
  ThumbsUp,
  History,
  Lightbulb,
  Pause,
  Play,
  Share2,
  Terminal,
  Code2,
  Users,
  WifiOff,
} from 'lucide-react';
import '@xyflow/react/dist/style.css';
import BrandMark from '../components/BrandMark';
import ResearchNode from '../components/ResearchNode';
import ActionModal from '../components/ActionModal';
import EngineModal from '../components/EngineModal';
import SandboxIDE from '../components/SandboxIDE';
import { getNodeColor, getNodeTypeStyle } from '../nodeStyles';
import { PROVIDERS, getLLMConfig, getLLMHeaders } from '../utils/llmConfig';
import { getStoredAuth } from '../utils/auth';
import { useTheme } from '../utils/theme';

const API = import.meta.env.VITE_API_URL || '/api';

function buildWorkspaceWsUrl(workspaceId) {
  const rawApi = (import.meta.env.VITE_API_URL || '').trim();
  if (/^https?:\/\//i.test(rawApi)) {
    const cleaned = rawApi.replace(/\/+$/, '').replace(/\/api$/i, '').replace(/\/+$/, '');
    const wsBase = cleaned
      .replace(/^https:\/\//i, 'wss://')
      .replace(/^http:\/\//i, 'ws://');
    return `${wsBase}/ws/${workspaceId}`;
  }
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}/ws/${workspaceId}`;
}

const nodeTypes = { research: ResearchNode };
const MAX_UNDO_HISTORY = 25;

let canvasMutationQueue = Promise.resolve();

function enqueueCanvasMutation(fn) {
  const next = canvasMutationQueue.then(fn, fn);
  canvasMutationQueue = next.catch(() => {});
  return next;
}

function isTextInputElement(target) {
  const candidates = [target, document.activeElement];
  return candidates.some((el) => {
    if (!(el instanceof Element)) return false;
    if (el instanceof HTMLElement && el.isContentEditable) return true;
    return Boolean(el.closest('input, textarea, select, [contenteditable="true"], .cm-editor'));
  });
}

const LAYOUT_GROUP_ORDER = [
  ['paper', 'question'],
  ['dataset', 'note'],
  ['experiment', 'error_fix'],
  ['result'],
];

const SEMANTIC_EDGE_LABELS = {
  cites: 'References',
  references: 'References',
  related_paper: 'References',
  extends: 'Extends research',
  extends_research: 'Extends research',
  contradicts: 'Contradicts findings',
  contradicts_findings: 'Contradicts findings',
  implements: 'Implements methodology',
  implements_methodology: 'Implements methodology',
  reference_repo: 'Implements methodology',
  reproduces: 'Reproduces results',
  reproduces_results: 'Reproduces results',
  produced: 'Produces output',
  produces_output: 'Produces output',
  depends_on: 'Depends on experiment',
  depends_on_experiment: 'Depends on experiment',
  uses_dataset: 'Uses dataset',
  relates_to: 'Related to',
};

function formatEdgeLabel(rawLabel) {
  const cleaned = String(rawLabel || '').trim();
  if (!cleaned) return 'Related to';
  const key = cleaned.toLowerCase().replace(/\s+/g, '_');
  if (SEMANTIC_EDGE_LABELS[key]) return SEMANTIC_EDGE_LABELS[key];
  return cleaned.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
}

function formatFriendlyActionTitle(log) {
  const raw = String(log?.action || '').trim();
  const match = raw.match(/^\[([^\]]+)\]\s*(.*)$/);
  if (!match) return raw || 'Workspace action';
  const tag = match[1].toUpperCase();
  const rest = match[2] || '';
  if (tag.startsWith('CREATE ')) {
    const kind = tag.replace('CREATE ', '').toLowerCase();
    return `Add ${kind}: ${rest}`;
  }
  if (tag === 'ADD RELATED PAPER') return `Add reference paper: ${rest}`;
  if (tag === 'ADD GITHUB REPO') return `Link code repository: ${rest}`;
  if (tag === 'UPDATE NODE') return `Update node: ${rest}`;
  if (tag === 'CONNECT') return `Connect nodes (${rest})`;
  if (tag === 'BUILD SANDBOX' || tag === 'PAPER AUTOPILOT') return `Build & verify sandbox: ${rest}`;
  if (tag === 'BUILDER CODE') return `Builder wrote code: ${rest}`;
  if (tag === 'BUILDER FIX') return `Builder fixed code: ${rest}`;
  if (tag === 'VERIFIER PASS') return `Verifier passed: ${rest}`;
  if (tag === 'VERIFIER FAIL') return `Verifier requested fix: ${rest}`;
  if (tag === 'VERIFY & FIX LOOP') return `Verify & fix loop: ${rest}`;
  if (tag === 'RUN EXPERIMENT' || tag === 'SANDBOX RUN') return `Run experiment: ${rest}`;
  if (tag === 'WRITE FILE') return `Write sandbox file: ${rest}`;
  if (tag === 'RUN SCRIPT') return `Run script: ${rest}`;
  if (tag === 'INSTALL DEPS') return 'Install dependencies';
  return rest || raw;
}

function summarizeActionGroup(actionLogs) {
  let papers = 0;
  let datasets = 0;
  let code = 0;
  let experiments = 0;
  let updates = 0;
  actionLogs.forEach((l) => {
    const act = String(l.action || '').toUpperCase();
    if (act.includes('PAPER')) papers += 1;
    else if (act.includes('DATASET')) datasets += 1;
    else if (act.includes('CODE') || act.includes('REPO') || act.includes('SANDBOX') || act.includes('WRITE FILE')) code += 1;
    else if (act.includes('EXPERIMENT') || act.includes('RESULT') || act.includes('RUN SCRIPT')) experiments += 1;
    else updates += 1;
  });
  const parts = [];
  if (papers) parts.push(`${papers} paper${papers > 1 ? 's' : ''}`);
  if (datasets) parts.push(`${datasets} dataset${datasets > 1 ? 's' : ''}`);
  if (code) parts.push(`${code} code/sandbox step${code > 1 ? 's' : ''}`);
  if (experiments) parts.push(`${experiments} experiment${experiments > 1 ? 's' : ''}`);
  if (updates) parts.push(`${updates} update${updates > 1 ? 's' : ''}`);
  const summaryList = parts.length > 0 ? parts.join(', ') : `${actionLogs.length} workspace actions`;
  const hasPending = actionLogs.some((l) => l.approval_status === 'pending');
  return hasPending
    ? `Prepared ${summaryList} for your review before applying to the research graph.`
    : `Updated your research graph with ${summaryList}.`;
}

function getOptionalAuthHeaders() {
  try {
    const token = localStorage.getItem('rg_token');
    return token ? { Authorization: `Bearer ${token}` } : {};
  } catch {
    return {};
  }
}

function tryParseJsonObject(value) {
  if (!value) return null;
  if (typeof value === 'object' && !Array.isArray(value)) {
    return Object.keys(value).length > 0 ? value : null;
  }
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed.startsWith('{')) return null;
  try {
    const parsed = JSON.parse(trimmed);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && Object.keys(parsed).length > 0) {
      return parsed;
    }
  } catch {
    return null;
  }
  return null;
}

function tryParseJsonArray(raw) {
  if (Array.isArray(raw)) return raw;
  if (typeof raw !== 'string') return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function extractInspectorDetails(content, metadata) {
  const parsedContent = tryParseJsonObject(content);
  const parsedMetadata = tryParseJsonObject(metadata);

  if (parsedContent) {
    return { metrics: parsedContent, prose: '', comments: parsedMetadata?.comments || [] };
  }

  const displayMeta = parsedMetadata ? { ...parsedMetadata } : null;
  const comments = Array.isArray(displayMeta?.comments) ? displayMeta.comments : [];
  if (displayMeta && 'comments' in displayMeta) {
    delete displayMeta.comments;
  }

  return {
    metrics: displayMeta && Object.keys(displayMeta).length > 0 ? displayMeta : null,
    prose: typeof content === 'string' ? content.trim() : '',
    comments,
  };
}

export default function WorkspaceCanvas() {
  const { id: routeWorkspaceId } = useParams();
  const { theme, toggleTheme } = useTheme();

  const [workspaceId, setWorkspaceId] = useState(null);
  const [nodes, setNodes] = useState([]);
  const [edges, setEdges] = useState([]);
  const [agents, setAgents] = useState([]);
  const [logs, setLogs] = useState([]);
  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const [pendingLogId, setPendingLogId] = useState(null);
  const [isTidyingLayout, setIsTidyingLayout] = useState(false);
  const [isResettingDemo, setIsResettingDemo] = useState(false);
  const [rfInstance, setRfInstance] = useState(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [viewMode, setViewMode] = useState('graph');
  const [topicFilter, setTopicFilter] = useState('');
  const [canvasTool, setCanvasTool] = useState('select');
  const [isRightPanning, setIsRightPanning] = useState(false);
  const [zoomPercent, setZoomPercent] = useState(100);
  const [newTagInput, setNewTagInput] = useState('');
  const [newCommentInput, setNewCommentInput] = useState('');
  const [newAgentName, setNewAgentName] = useState('');
  const [newAgentRole, setNewAgentRole] = useState('');
  const [selectedNode, setSelectedNode] = useState(null);
  const [modalMode, setModalMode] = useState(null);
  const [isModalSubmitting, setIsModalSubmitting] = useState(false);
  const [toast, setToast] = useState(null);
  const [sidebarTab, setSidebarTab] = useState('activity');
  const [llmConfig, setLlmConfig] = useState(getLLMConfig);
  const [isEngineModalOpen, setIsEngineModalOpen] = useState(false);
  const [isSandboxOpen, setIsSandboxOpen] = useState(false);
  const [sandboxPaperNodeId, setSandboxPaperNodeId] = useState('');
  const [sandboxNodeId, setSandboxNodeId] = useState('');
  const [sandboxNodeTitle, setSandboxNodeTitle] = useState('');
  const [chatInput, setChatInput] = useState('');
  const [chatAutoApprove, setChatAutoApprove] = useState(true);
  const [isChatSending, setIsChatSending] = useState(false);
  const [isEditingNode, setIsEditingNode] = useState(false);
  const [showInspectorOrganize, setShowInspectorOrganize] = useState(false);
  const [editTitle, setEditTitle] = useState('');
  const [editUrl, setEditUrl] = useState('');
  const [editContent, setEditContent] = useState('');
  const [editMetadata, setEditMetadata] = useState('');
  const [isSavingNode, setIsSavingNode] = useState(false);
  const [liveCursors, setLiveCursors] = useState({});
  const [isOffline, setIsOffline] = useState(!navigator.onLine);
  const [nextSuggestions, setNextSuggestions] = useState(null);
  const [isSuggesting, setIsSuggesting] = useState(false);
  const [timelineData, setTimelineData] = useState(null);
  const [timelineStep, setTimelineStep] = useState(0);
  const [isPlayingTimeline, setIsPlayingTimeline] = useState(false);
  const [redirectLogId, setRedirectLogId] = useState(null);
  const [redirectFeedback, setRedirectFeedback] = useState('');
  const [offlineQueueCount, setOfflineQueueCount] = useState(0);
  const [isShareOpen, setIsShareOpen] = useState(false);
  const [shareUrl, setShareUrl] = useState('');
  const [shareMeta, setShareMeta] = useState(null);
  const [isRefreshingShare, setIsRefreshingShare] = useState(false);
  const [openTopMenu, setOpenTopMenu] = useState(null);
  const [sidebarWidth, setSidebarWidth] = useState(380);
  const [isResizingSidebar, setIsResizingSidebar] = useState(false);
  const [expandedActionGroups, setExpandedActionGroups] = useState({});
  const [isTeamModalOpen, setIsTeamModalOpen] = useState(false);
  const [mobilePane, setMobilePane] = useState('canvas');
  const [isListening, setIsListening] = useState(false);
  const [ratedLogs, setRatedLogs] = useState({});
  const [isPendingTrayExpanded, setIsPendingTrayExpanded] = useState(true);
  const [virtualMeasured, setVirtualMeasured] = useState({});
  const chatAbortRef = useRef(null);
  const recognitionRef = useRef(null);
  const nodesRef = useRef([]);
  const edgesRef = useRef([]);
  const undoStackRef = useRef([]);
  const dragStartPosRef = useRef({});
  const supportsVoice = typeof window !== 'undefined' && Boolean(window.SpeechRecognition || window.webkitSpeechRecognition);

  useEffect(() => {
    nodesRef.current = nodes;
  }, [nodes]);

  useEffect(() => {
    edgesRef.current = edges;
  }, [edges]);

  useEffect(() => {
    undoStackRef.current = [];
    dragStartPosRef.current = {};
  }, [workspaceId]);

  const pushUndoEntry = useCallback((entry) => {
    if (!entry) return;
    const next = [...undoStackRef.current, entry];
    undoStackRef.current =
      next.length > MAX_UNDO_HISTORY ? next.slice(next.length - MAX_UNDO_HISTORY) : next;
  }, []);

  const trackMutation = useCallback((fn) => enqueueCanvasMutation(fn), []);

  const buildNodeSnapshot = useCallback(
    (rfNode) => {
      const rawMeta = rfNode?.data?.metadata;
      const metadata_json =
        typeof rawMeta === 'string'
          ? rawMeta || '{}'
          : rawMeta && typeof rawMeta === 'object'
            ? JSON.stringify(rawMeta)
            : '{}';
      const tags = Array.isArray(rfNode?.data?.tags) ? rfNode.data.tags : [];
      return {
        id: rfNode.id,
        workspace_id: workspaceId,
        type: rfNode?.data?.type || 'note',
        title: rfNode?.data?.title || 'Untitled',
        url: rfNode?.data?.url || '',
        content: typeof rfNode?.data?.content === 'string' ? rfNode.data.content : '',
        metadata_json,
        tags_json: JSON.stringify(tags),
        group_id: rfNode?.data?.groupId || null,
        pos_x: Number(rfNode?.position?.x ?? 0),
        pos_y: Number(rfNode?.position?.y ?? 0),
      };
    },
    [workspaceId]
  );

  const buildEdgeSnapshot = useCallback(
    (rfEdge) => ({
      id: rfEdge.id,
      workspace_id: workspaceId,
      source_id: rfEdge.source,
      target_id: rfEdge.target,
      label: typeof rfEdge.label === 'string' ? rfEdge.label : 'relates_to',
      is_ai_suggested: Boolean(rfEdge?.data?.isAiSuggested),
    }),
    [workspaceId]
  );

  const remapNodeIdInUndoStack = useCallback((oldNodeId, newNodeId) => {
    if (!oldNodeId || !newNodeId || oldNodeId === newNodeId) return;
    undoStackRef.current = undoStackRef.current.map((entry) => {
      if (entry.type === 'move_node' && entry.nodeId === oldNodeId) {
        return { ...entry, nodeId: newNodeId };
      }
      if (entry.type === 'create_node' && entry.nodeId === oldNodeId) {
        return { ...entry, nodeId: newNodeId };
      }
      if (entry.type === 'delete_node') {
        const nextNode =
          entry.node?.id === oldNodeId ? { ...entry.node, id: newNodeId } : entry.node;
        const nextEdges = Array.isArray(entry.edges)
          ? entry.edges.map((e) => ({
              ...e,
              source_id: e.source_id === oldNodeId ? newNodeId : e.source_id,
              target_id: e.target_id === oldNodeId ? newNodeId : e.target_id,
            }))
          : entry.edges;
        return { ...entry, node: nextNode, edges: nextEdges };
      }
      if (entry.type === 'delete_edge' && entry.edge) {
        return {
          ...entry,
          edge: {
            ...entry.edge,
            source_id: entry.edge.source_id === oldNodeId ? newNodeId : entry.edge.source_id,
            target_id: entry.edge.target_id === oldNodeId ? newNodeId : entry.edge.target_id,
          },
        };
      }
      return entry;
    });
  }, []);

  const remapEdgeIdInUndoStack = useCallback((oldEdgeId, newEdgeId) => {
    if (!oldEdgeId || !newEdgeId || oldEdgeId === newEdgeId) return;
    undoStackRef.current = undoStackRef.current.map((entry) =>
      entry.type === 'create_edge' && entry.edgeId === oldEdgeId
        ? { ...entry, edgeId: newEdgeId }
        : entry
    );
  }, []);

  const startSidebarResize = useCallback((e) => {
    e.preventDefault();
    setIsResizingSidebar(true);
    const startX = e.clientX;
    const startWidth = sidebarWidth;
    const handleMouseMove = (moveEvent) => {
      const delta = startX - moveEvent.clientX;
      const next = Math.max(320, Math.min(580, startWidth + delta));
      setSidebarWidth(next);
    };
    const handleMouseUp = () => {
      setIsResizingSidebar(false);
      window.removeEventListener('mousemove', handleMouseMove);
      window.removeEventListener('mouseup', handleMouseUp);
    };
    window.addEventListener('mousemove', handleMouseMove);
    window.addEventListener('mouseup', handleMouseUp);
  }, [sidebarWidth]);

  useEffect(() => {
    if (!openTopMenu) return undefined;
    const handlePointerDown = (e) => {
      if (!e.target.closest('.rg-topbar-dropdown')) {
        setOpenTopMenu(null);
      }
    };
    const handleKeyDown = (e) => {
      if (e.key === 'Escape') setOpenTopMenu(null);
    };
    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [openTopMenu]);

  useEffect(() => {
    if (!toast) return undefined;
    const timer = setTimeout(() => setToast(null), 4500);
    return () => clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    if (!isRightPanning) return undefined;
    const stopRightPan = () => setIsRightPanning(false);
    window.addEventListener('mouseup', stopRightPan);
    window.addEventListener('blur', stopRightPan);
    return () => {
      window.removeEventListener('mouseup', stopRightPan);
      window.removeEventListener('blur', stopRightPan);
    };
  }, [isRightPanning]);

  const queueOfflineMutation = useCallback((wsId, mutation) => {
    if (!wsId) return;
    const key = `rg_offline_queue_${wsId}`;
    const existing = JSON.parse(localStorage.getItem(key) || '[]');
    const next = [...existing, mutation];
    localStorage.setItem(key, JSON.stringify(next));
    setOfflineQueueCount(next.length);
  }, []);

  // Delete a node from PostgreSQL (or queue offline) and remove from canvas
  const deleteNode = useCallback(
    async (nodeId) => {
      if (!String(nodeId || '').startsWith('pending_node_')) {
        const targetNode = nodesRef.current.find((n) => n.id === nodeId);
        if (targetNode) {
          const connectedEdges = edgesRef.current.filter(
            (e) =>
              !String(e.id || '').startsWith('pending_edge_') &&
              (e.source === nodeId || e.target === nodeId)
          );
          pushUndoEntry({
            type: 'delete_node',
            node: buildNodeSnapshot(targetNode),
            edges: connectedEdges.map(buildEdgeSnapshot),
          });
        }
      }
      setNodes((nds) => nds.filter((n) => n.id !== nodeId));
      setEdges((eds) => eds.filter((e) => e.source !== nodeId && e.target !== nodeId));
      setSelectedNode((prev) => (prev?.id === nodeId ? null : prev));
      try {
        if (!navigator.onLine) throw new Error('offline');
        await trackMutation(() => fetch(`${API}/nodes/${nodeId}`, { method: 'DELETE' }));
      } catch {
        if (workspaceId && !String(nodeId).startsWith('offline_')) {
          queueOfflineMutation(workspaceId, { op: 'delete_node', nodeId });
        }
      }
    },
    [workspaceId, queueOfflineMutation, pushUndoEntry, buildNodeSnapshot, buildEdgeSnapshot, trackMutation]
  );

  const openSandboxForNode = useCallback(async (nodeId = '', linkedPaperId = '', nodeTitle = '') => {
    if (nodeId) {
      setSandboxNodeId(nodeId);
      setSandboxPaperNodeId(linkedPaperId || '');
      setSandboxNodeTitle(nodeTitle || '');
      setIsSandboxOpen(true);
      return;
    }

    // Guard virtual unaccepted nodes before calling backend
    if (String(linkedPaperId || '').startsWith('pending_node_')) {
      setToast({
        message: 'Accept this proposed paper node first before reproducing it in the Sandbox.',
        type: 'error',
      });
      return;
    }

    // Clicked "Reproduce" on a paper node: reuse linked code sandbox if one already exists!
    if (linkedPaperId && workspaceId) {
      const directMetaNode = nodesRef.current.find(
        (nd) =>
          (nd.data?.type === 'code' || nd.data?.type === 'experiment') &&
          nd.data?.paperNodeId === linkedPaperId
      );
      if (directMetaNode) {
        setSandboxNodeId(directMetaNode.id);
        setSandboxPaperNodeId(linkedPaperId);
        setSandboxNodeTitle(directMetaNode.data?.title || nodeTitle || '');
        setIsSandboxOpen(true);
        return;
      }

      const linkedEdge = edgesRef.current.find(
        (e) =>
          (e.source === linkedPaperId || e.target === linkedPaperId) &&
          nodesRef.current.some(
            (nd) =>
              (nd.id === e.target || nd.id === e.source) &&
              nd.id !== linkedPaperId &&
              (nd.data?.type === 'code' || nd.data?.type === 'experiment')
          )
      );
      if (linkedEdge) {
        const peerId = linkedEdge.source === linkedPaperId ? linkedEdge.target : linkedEdge.source;
        const peerNode = nodesRef.current.find((nd) => nd.id === peerId);
        if (peerNode) {
          setSandboxNodeId(peerNode.id);
          setSandboxPaperNodeId(linkedPaperId);
          setSandboxNodeTitle(peerNode.data?.title || nodeTitle || '');
          setIsSandboxOpen(true);
          return;
        }
      }

      // Otherwise run the two-agent Builder <-> Verifier reproduction autopilot directly!
      setToast({
        message: 'Experiment Agent writing code & Logical Verifier Bot checking reproduction...',
        type: 'success',
      });
      try {
        const res = await fetch(`${API}/workspaces/${workspaceId}/sandbox/autopilot`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...getOptionalAuthHeaders(),
            ...getLLMHeaders(),
          },
          body: JSON.stringify({ node_id: linkedPaperId }),
        });
        const autoRes = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new Error(autoRes?.detail || 'Autopilot reproduction failed');
        }
        await refreshGraph(workspaceId);
        await fetchAgentData();
        const ver = autoRes?.scaffold?.verification || {};
        setToast({
          message:
            ver.verdict === 'PASS'
              ? `Verified in ${ver.attempts || 1} round(s) by Logical Verifier Bot.`
              : `Code generated (${ver.verdict || 'needs review'}) — open Sandbox IDE to inspect.`,
          type: ver.verdict === 'PASS' ? 'success' : 'error',
        });
        if (autoRes?.code_node_id) {
          setSandboxNodeId(autoRes.code_node_id);
          setSandboxPaperNodeId(linkedPaperId);
          setSandboxNodeTitle(`Sandbox: ${nodeTitle || 'Reproduction'}`);
          setIsSandboxOpen(true);
        }
        return;
      } catch (err) {
        setToast({ message: err?.message || 'Could not auto-generate sandbox.', type: 'error' });
        return;
      }
    }

    setSandboxNodeId('');
    setSandboxPaperNodeId(linkedPaperId || '');
    setSandboxNodeTitle(nodeTitle || '');
    setIsSandboxOpen(true);
  }, [workspaceId]);

  // Helper to format a DB node into a custom ResearchNode
  const formatNode = useCallback(
    (n) => {
      const metaObj = tryParseJsonObject(n.metadata_json) || {};
      const comments = Array.isArray(metaObj.comments) ? metaObj.comments : [];
      return {
        id: n.id,
        type: 'research',
        position: { x: n.pos_x, y: n.pos_y },
        data: {
          type: n.type,
          title: n.title,
          url: n.url || '',
          content: n.content,
          metadata: n.metadata_json,
          paperNodeId: metaObj.paper_node_id || '',
          tags: tryParseJsonArray(n.tags_json),
          groupId: n.group_id || '',
          commentsCount: comments.length,
          onDelete: deleteNode,
          onOpenSandbox: (nid, pid) => openSandboxForNode(nid, pid, n.title),
        },
      };
    },
    [deleteNode, openSandboxForNode]
  );

  // Helper to reload nodes and edges from DB (with offline cache fallback)
  const refreshGraph = useCallback(
    async (wsId) => {
      if (!wsId) return;
      try {
        const graphRes = await fetch(`${API}/workspaces/${wsId}/graph`);
        if (!graphRes.ok) throw new Error('Network error');
        const graph = await graphRes.json();
        localStorage.setItem(`rg_offline_cache_${wsId}`, JSON.stringify(graph));
        const formattedNodes = graph.nodes.map(formatNode);
        setNodes(formattedNodes);
        setSelectedNode((prev) =>
          prev ? formattedNodes.find((n) => n.id === prev.id) || null : null
        );
        setEdges(
          graph.edges.map((e) => ({
            id: e.id,
            source: e.source_id,
            target: e.target_id,
            label: e.label,
            data: { isAiSuggested: Boolean(e.is_ai_suggested) },
          }))
        );
      } catch {
        const cached = localStorage.getItem(`rg_offline_cache_${wsId}`);
        if (cached) {
          const graph = JSON.parse(cached);
          setNodes((graph.nodes || []).map(formatNode));
          setEdges(
            (graph.edges || []).map((e) => ({
              id: e.id,
              source: e.source_id,
              target: e.target_id,
              label: e.label,
              data: { isAiSuggested: Boolean(e.is_ai_suggested) },
            }))
          );
        }
      }
    },
    [formatNode]
  );

  // Pop and reverse the latest reversible canvas action, syncing back to the server
  const performUndo = useCallback(() => {
    const wsId = workspaceId;
    if (!wsId || undoStackRef.current.length === 0) return;

    const stack = undoStackRef.current;
    const entry = stack[stack.length - 1];
    undoStackRef.current = stack.slice(0, -1);

    if (entry.type === 'move_node') {
      setNodes((nds) =>
        nds.map((n) =>
          n.id === entry.nodeId ? { ...n, position: { x: entry.prevPos.x, y: entry.prevPos.y } } : n
        )
      );
      setSelectedNode((prev) =>
        prev?.id === entry.nodeId
          ? { ...prev, position: { x: entry.prevPos.x, y: entry.prevPos.y } }
          : prev
      );
      setToast({ message: 'Undid node move', type: 'success' });

      trackMutation(async () => {
        try {
          const res = await fetch(`${API}/nodes/${entry.nodeId}/position`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json', ...getOptionalAuthHeaders() },
            body: JSON.stringify({ pos_x: entry.prevPos.x, pos_y: entry.prevPos.y }),
          });
          if (!res.ok) throw new Error('Failed to undo node move');
          await refreshGraph(wsId);
        } catch {
          setToast({ message: 'Could not sync node move undo to server.', type: 'error' });
          await refreshGraph(wsId);
        }
      });
    } else if (entry.type === 'create_node') {
      setNodes((nds) => nds.filter((n) => n.id !== entry.nodeId));
      setEdges((eds) =>
        eds.filter((e) => e.source !== entry.nodeId && e.target !== entry.nodeId)
      );
      setSelectedNode((prev) => (prev?.id === entry.nodeId ? null : prev));
      setToast({ message: 'Undid node creation', type: 'success' });

      trackMutation(async () => {
        try {
          const res = await fetch(`${API}/nodes/${entry.nodeId}`, {
            method: 'DELETE',
            headers: { ...getOptionalAuthHeaders() },
          });
          if (!res.ok) throw new Error('Failed to undo node creation');
          await refreshGraph(wsId);
        } catch {
          setToast({ message: 'Could not sync node creation undo to server.', type: 'error' });
          await refreshGraph(wsId);
        }
      });
    } else if (entry.type === 'delete_node' && entry.node) {
      const { id: oldNodeId, ...nodeCreatePayload } = entry.node;
      const optimisticNode = formatNode({ ...nodeCreatePayload, id: oldNodeId });
      setNodes((nds) =>
        nds.some((n) => n.id === oldNodeId) ? nds : [...nds, optimisticNode]
      );
      if (Array.isArray(entry.edges) && entry.edges.length > 0) {
        setEdges((eds) => {
          const existingIds = new Set(eds.map((e) => e.id));
          const restored = entry.edges
            .filter((e) => !existingIds.has(e.id))
            .map((e) => ({
              id: e.id,
              source: e.source_id,
              target: e.target_id,
              label: e.label,
              data: { isAiSuggested: Boolean(e.is_ai_suggested) },
            }));
          return restored.length > 0 ? [...eds, ...restored] : eds;
        });
      }
      setToast({ message: 'Undid node deletion', type: 'success' });

      trackMutation(async () => {
        try {
          const res = await fetch(`${API}/nodes`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...getOptionalAuthHeaders() },
            body: JSON.stringify({
              ...nodeCreatePayload,
              workspace_id: nodeCreatePayload.workspace_id || wsId,
            }),
          });
          if (!res.ok) throw new Error('Failed to restore node');
          const createdNode = await res.json();
          const newNodeId = createdNode?.id || oldNodeId;
          if (newNodeId !== oldNodeId) {
            remapNodeIdInUndoStack(oldNodeId, newNodeId);
          }

          if (Array.isArray(entry.edges) && entry.edges.length > 0) {
            for (const edgeSnap of entry.edges) {
              const source_id =
                edgeSnap.source_id === oldNodeId ? newNodeId : edgeSnap.source_id;
              const target_id =
                edgeSnap.target_id === oldNodeId ? newNodeId : edgeSnap.target_id;
              try {
                const edgeRes = await fetch(`${API}/edges`, {
                  method: 'POST',
                  headers: { 'Content-Type': 'application/json', ...getOptionalAuthHeaders() },
                  body: JSON.stringify({
                    workspace_id: edgeSnap.workspace_id || wsId,
                    source_id,
                    target_id,
                    label: edgeSnap.label || 'relates_to',
                  }),
                });
                if (edgeRes.ok) {
                  const createdEdge = await edgeRes.json().catch(() => null);
                  if (createdEdge?.id && edgeSnap.id && createdEdge.id !== edgeSnap.id) {
                    remapEdgeIdInUndoStack(edgeSnap.id, createdEdge.id);
                  }
                }
              } catch {
                // Skip un-restorable edge if peer endpoint is absent
              }
            }
          }
          await refreshGraph(wsId);
        } catch {
          setToast({ message: 'Could not sync node deletion undo to server.', type: 'error' });
          await refreshGraph(wsId);
        }
      });
    } else if (entry.type === 'create_edge') {
      setEdges((eds) => eds.filter((e) => e.id !== entry.edgeId));
      setToast({ message: 'Undid edge creation', type: 'success' });

      trackMutation(async () => {
        try {
          const res = await fetch(`${API}/edges/${entry.edgeId}`, {
            method: 'DELETE',
            headers: { ...getOptionalAuthHeaders() },
          });
          if (!res.ok) throw new Error('Failed to undo edge creation');
          await refreshGraph(wsId);
        } catch {
          setToast({ message: 'Could not sync edge creation undo to server.', type: 'error' });
          await refreshGraph(wsId);
        }
      });
    } else if (entry.type === 'delete_edge' && entry.edge) {
      const { id: oldEdgeId, is_ai_suggested: isAiSuggested, ...edgeCreatePayload } = entry.edge;
      setEdges((eds) =>
        eds.some((e) => e.id === oldEdgeId)
          ? eds
          : [
              ...eds,
              {
                id: oldEdgeId,
                source: edgeCreatePayload.source_id,
                target: edgeCreatePayload.target_id,
                label: edgeCreatePayload.label,
                data: { isAiSuggested: Boolean(isAiSuggested) },
              },
            ]
      );
      setToast({ message: 'Undid edge deletion', type: 'success' });

      trackMutation(async () => {
        try {
          const res = await fetch(`${API}/edges`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...getOptionalAuthHeaders() },
            body: JSON.stringify({
              workspace_id: edgeCreatePayload.workspace_id || wsId,
              source_id: edgeCreatePayload.source_id,
              target_id: edgeCreatePayload.target_id,
              label: edgeCreatePayload.label || 'relates_to',
            }),
          });
          if (!res.ok) throw new Error('Failed to restore edge');
          const createdEdge = await res.json().catch(() => null);
          if (createdEdge?.id && oldEdgeId && createdEdge.id !== oldEdgeId) {
            remapEdgeIdInUndoStack(oldEdgeId, createdEdge.id);
          }
          await refreshGraph(wsId);
        } catch {
          setToast({ message: 'Could not sync edge deletion undo to server.', type: 'error' });
          await refreshGraph(wsId);
        }
      });
    }
  }, [
    workspaceId,
    formatNode,
    refreshGraph,
    trackMutation,
    remapNodeIdInUndoStack,
    remapEdgeIdInUndoStack,
  ]);

  // Global Ctrl+Z / Cmd+Z canvas undo shortcut (ignored inside text inputs, CodeMirror, SandboxIDE, or modals)
  useEffect(() => {
    const handleKeyDown = (e) => {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== 'z') {
        return;
      }
      const hasOpenModal =
        isSandboxOpen ||
        Boolean(modalMode) ||
        isEngineModalOpen ||
        isTeamModalOpen ||
        Boolean(document.querySelector('.rg-modal-backdrop, [role="dialog"][aria-modal="true"]'));
      if (hasOpenModal || isTextInputElement(e.target)) {
        return;
      }
      if (undoStackRef.current.length === 0) {
        return;
      }
      e.preventDefault();
      performUndo();
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isSandboxOpen, modalMode, isEngineModalOpen, isTeamModalOpen, performUndo]);

  // Offline-first listener & automatic mutation queue sync on reconnect
  useEffect(() => {
    if (workspaceId) {
      const existing = JSON.parse(localStorage.getItem(`rg_offline_queue_${workspaceId}`) || '[]');
      setOfflineQueueCount(existing.length);
    }

    const flushOfflineQueue = async (wsId) => {
      const key = `rg_offline_queue_${wsId}`;
      const queue = JSON.parse(localStorage.getItem(key) || '[]');
      if (queue.length === 0) return;
      for (const item of queue) {
        try {
          if (item.op === 'create_node') {
            await fetch(`${API}/nodes`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(item.payload),
            });
          } else if (item.op === 'patch_node') {
            await fetch(`${API}/nodes/${item.nodeId}`, {
              method: 'PATCH',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(item.payload),
            });
          } else if (item.op === 'delete_node') {
            await fetch(`${API}/nodes/${item.nodeId}`, { method: 'DELETE' });
          }
        } catch {
          // Keep going for remaining items
        }
      }
      localStorage.removeItem(key);
      setOfflineQueueCount(0);
      setToast({ message: `Synced ${queue.length} offline edit(s) to server.`, type: 'success' });
    };

    const goOffline = () => setIsOffline(true);
    const goOnline = async () => {
      setIsOffline(false);
      if (workspaceId) {
        await flushOfflineQueue(workspaceId);
        await refreshGraph(workspaceId);
      }
    };
    window.addEventListener('offline', goOffline);
    window.addEventListener('online', goOnline);
    return () => {
      window.removeEventListener('offline', goOffline);
      window.removeEventListener('online', goOnline);
    };
  }, [workspaceId, refreshGraph]);

  // 1. Load or create workspace + graph
  useEffect(() => {
    async function init() {
      let wsId = routeWorkspaceId || localStorage.getItem('rg_workspace_id');
      if (!wsId) {
        const wsRes = await fetch(`${API}/workspaces`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...getOptionalAuthHeaders() },
          body: JSON.stringify({ name: 'SMOTE Research Workspace' }),
        });
        const ws = await wsRes.json();
        wsId = ws.id;
      }
      localStorage.setItem('rg_workspace_id', wsId);
      setWorkspaceId(wsId);
      await refreshGraph(wsId);
    }
    init();
  }, [routeWorkspaceId, refreshGraph]);

  // 2. Poll Agents & Live Activity Feed every 3 seconds
  const fetchAgentData = useCallback(async () => {
    if (!workspaceId) return;
    const [agentsRes, logsRes] = await Promise.all([
      fetch(`${API}/agents`),
      fetch(`${API}/workspaces/${workspaceId}/logs`),
    ]);
    setAgents(await agentsRes.json());
    setLogs(await logsRes.json());
  }, [workspaceId]);

  useEffect(() => {
    fetchAgentData();
    const interval = setInterval(fetchAgentData, 3000);
    return () => clearInterval(interval);
  }, [fetchAgentData]);

  // WebSocket live stream for real-time Stitch-style agent cursors & graph updates
  useEffect(() => {
    if (!workspaceId) return undefined;
    const ws = new WebSocket(buildWorkspaceWsUrl(workspaceId));
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.event === 'cursor_move' && msg.agent_id) {
          setLiveCursors((prev) => ({
            ...prev,
            [msg.agent_id]: {
              agent_name: msg.agent_name || 'Agent',
              x: Number(msg.x || 180),
              y: Number(msg.y || 160),
              label: msg.label || 'Working...',
              ts: Date.now(),
            },
          }));
        } else if (msg.event === 'graph_updated') {
          refreshGraph(workspaceId);
          fetchAgentData();
        }
      } catch {
        // Ignore malformed WS frames
      }
    };
    const cleanup = setInterval(() => {
      const now = Date.now();
      setLiveCursors((prev) => {
        const next = {};
        let changed = false;
        Object.entries(prev).forEach(([k, v]) => {
          if (now - v.ts < 5500) {
            next[k] = v;
          } else {
            changed = true;
          }
        });
        return changed ? next : prev;
      });
    }, 1500);
    return () => {
      clearInterval(cleanup);
      ws.close();
    };
  }, [workspaceId, refreshGraph, fetchAgentData]);

  // Auto-advance Replayable Evolution Timeline
  useEffect(() => {
    if (!isPlayingTimeline || !timelineData) return undefined;
    const maxSteps = timelineData.nodes?.length || 0;
    if (timelineStep >= maxSteps) {
      setIsPlayingTimeline(false);
      return undefined;
    }
    const timer = setTimeout(() => setTimelineStep((s) => s + 1), 750);
    return () => clearTimeout(timer);
  }, [isPlayingTimeline, timelineStep, timelineData]);

  // React Flow v13 state handlers
  const onNodesChange = useCallback((changes) => {
    const changeList = Array.isArray(changes)
      ? changes
      : typeof changes?.toArray === 'function'
        ? changes.toArray()
        : [];
    const vDimChanges = changeList.filter(
      (c) => c.type === 'dimensions' && String(c.id || '').startsWith('pending_node_') && c.dimensions
    );
    if (vDimChanges.length > 0) {
      setVirtualMeasured((prev) => {
        let next = prev;
        for (const ch of vDimChanges) {
          const cur = prev[ch.id];
          if (!cur || cur.width !== ch.dimensions.width || cur.height !== ch.dimensions.height) {
            if (next === prev) next = { ...prev };
            next[ch.id] = { width: ch.dimensions.width, height: ch.dimensions.height };
          }
        }
        return next;
      });
    }
    if (typeof changes?.applyTo === 'function') {
      setNodes((nds) => changes.applyTo(nds));
    }
  }, []);
  const onEdgesChange = useCallback(
    (changes) => setEdges((eds) => changes.applyTo(eds)),
    []
  );

  // Keyboard Backspace/Delete support for nodes and edges
  const onNodesDelete = useCallback(
    async (deleted) => {
      const realDeleted = (deleted || []).filter(
        (n) => !String(n.id || '').startsWith('pending_node_')
      );
      setSelectedNode((prev) =>
        prev && realDeleted.some((node) => node.id === prev.id) ? null : prev
      );
      for (const node of realDeleted) {
        await trackMutation(() => fetch(`${API}/nodes/${node.id}`, { method: 'DELETE' }));
      }
    },
    [trackMutation]
  );

  const onEdgesDelete = useCallback(
    async (deleted) => {
      const realDeleted = (deleted || []).filter(
        (e) => !String(e.id || '').startsWith('pending_edge_')
      );
      for (const edge of realDeleted) {
        await trackMutation(() => fetch(`${API}/edges/${edge.id}`, { method: 'DELETE' }));
      }
    },
    [trackMutation]
  );

  // Record undo entries once React Flow finishes collecting deleted nodes & edges together
  const handleElementsDelete = useCallback(
    ({ nodes: deletedNodes = [], edges: deletedEdges = [] }) => {
      const realNodes = deletedNodes.filter(
        (n) => !String(n.id || '').startsWith('pending_node_')
      );
      const realEdges = deletedEdges.filter(
        (e) => !String(e.id || '').startsWith('pending_edge_')
      );
      const deletedNodeIds = new Set(realNodes.map((n) => n.id));
      const assignedEdgeIds = new Set();

      for (const node of realNodes) {
        const connected = realEdges.filter(
          (e) =>
            !assignedEdgeIds.has(e.id) &&
            (e.source === node.id || e.target === node.id)
        );
        connected.forEach((e) => assignedEdgeIds.add(e.id));
        pushUndoEntry({
          type: 'delete_node',
          node: buildNodeSnapshot(node),
          edges: connected.map(buildEdgeSnapshot),
        });
      }

      for (const edge of realEdges) {
        if (!deletedNodeIds.has(edge.source) && !deletedNodeIds.has(edge.target)) {
          pushUndoEntry({
            type: 'delete_edge',
            edge: buildEdgeSnapshot(edge),
          });
        }
      }
    },
    [pushUndoEntry, buildNodeSnapshot, buildEdgeSnapshot]
  );

  const onNodeDragStart = useCallback((_, node, draggedNodes) => {
    const list = Array.isArray(draggedNodes) && draggedNodes.length > 0 ? draggedNodes : [node];
    for (const n of list) {
      if (!n?.id || String(n.id).startsWith('pending_node_')) continue;
      dragStartPosRef.current[n.id] = { x: n.position.x, y: n.position.y };
    }
  }, []);

  // Save node position when dropped
  const onNodeDragStop = useCallback(
    async (_, node, draggedNodes) => {
      const list = Array.isArray(draggedNodes) && draggedNodes.length > 0 ? draggedNodes : [node];
      const movedNodes = [];
      for (const n of list) {
        if (!n?.id || String(n.id).startsWith('pending_node_')) continue;
        const prevPos = dragStartPosRef.current[n.id];
        delete dragStartPosRef.current[n.id];
        if (prevPos && (prevPos.x !== n.position.x || prevPos.y !== n.position.y)) {
          pushUndoEntry({ type: 'move_node', nodeId: n.id, prevPos });
          movedNodes.push(n);
        } else if (!prevPos) {
          movedNodes.push(n);
        }
      }
      for (const n of movedNodes) {
        await trackMutation(() =>
          fetch(`${API}/nodes/${n.id}/position`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ pos_x: n.position.x, pos_y: n.position.y }),
          })
        );
      }
    },
    [pushUndoEntry, trackMutation]
  );

  // Save new edge when connected, then ask AI to review & suggest semantic label (HITL)
  const onConnect = useCallback(
    async (params) => {
      if (!workspaceId) return;
      const saved = await trackMutation(async () => {
        const res = await fetch(`${API}/edges`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            workspace_id: workspaceId,
            source_id: params.source,
            target_id: params.target,
            label: 'relates_to',
          }),
        });
        return res.json();
      });
      setEdges((eds) =>
        addEdge(
          {
            ...params,
            id: saved.id,
            label: saved.label,
            data: { isAiSuggested: false },
          },
          eds
        )
      );
      if (saved?.id) {
        pushUndoEntry({ type: 'create_edge', edgeId: saved.id });
      }

      if (navigator.onLine && saved?.id) {
        fetch(`${API}/workspaces/${workspaceId}/edges/review`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...getLLMHeaders() },
          body: JSON.stringify({
            edge_id: saved.id,
            source_id: params.source,
            target_id: params.target,
          }),
        })
          .then((r) => (r.ok ? r.json() : null))
          .then((rev) => {
            if (rev?.log_id) {
              fetchAgentData();
              setSidebarTab('activity');
              setToast({
                message: `AI reviewed connection — approve '${rev.suggested_label}' in Activity.`,
                type: 'success',
              });
            }
          })
          .catch(() => {});
      }
    },
    [workspaceId, fetchAgentData, trackMutation, pushUndoEntry]
  );

  // Submit handler for ActionModal (Add Paper/Question/Note/Group, Sandbox Experiment, or AI Harness)
  const handleModalSubmit = async ({ title, url, content, tags, goal, autoApprove, runAutopilot }) => {
    if (!workspaceId || !modalMode || isModalSubmitting) return;
    setIsModalSubmitting(true);

    try {
      if (modalMode === 'harness') {
        const res = await fetch(`${API}/workspaces/${workspaceId}/agents/dispatch`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...getLLMHeaders() },
          body: JSON.stringify({ goal, auto_approve: Boolean(autoApprove) }),
        });
        const data = await res.json();
        if (data?.error) {
          setToast({ message: data.error, type: 'error' });
          return;
        }
        await refreshGraph(workspaceId);
        await fetchAgentData();
        setSidebarTab('activity');
        const chosenName = data.controller?.chosen_agent?.name || 'Harness Agent';
        setToast({
          message: autoApprove
            ? `${chosenName} executed ${data.executed?.length || 0} action(s) (${data.internet_calls || 0} web calls).`
            : `${chosenName} proposed ${data.proposed_count || 0} action(s) for review.`,
          type: 'success',
        });
      } else if (modalMode === 'sandbox') {
        const res = await fetch(`${API}/workspaces/${workspaceId}/agents/experiment/sandbox`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...getLLMHeaders() },
          body: JSON.stringify({ goal }),
        });
        const data = await res.json();
        if (data?.error) {
          setToast({ message: data.error, type: 'error' });
          return;
        }
        await refreshGraph(workspaceId);
        await fetchAgentData();
        setToast({
          message: `Sandbox run finished (consulted ${data.memory_consulted || 0} memory records).`,
          type: 'success',
        });
      } else {
        const pos_x = Math.floor(Math.random() * 400) + 50;
        const pos_y = Math.floor(Math.random() * 300) + 50;
        const nodePayload = {
          workspace_id: workspaceId,
          type: modalMode,
          title,
          url: url || '',
          content: content || '',
          tags_json: JSON.stringify(Array.isArray(tags) ? tags : []),
          pos_x,
          pos_y,
        };

        try {
          if (!navigator.onLine) throw new Error('offline');
          const saved = await trackMutation(async () => {
            const res = await fetch(`${API}/nodes`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(nodePayload),
            });
            if (!res.ok) throw new Error('Failed');
            return res.json();
          });
          setNodes((nds) => [...nds, formatNode(saved)]);
          if (saved?.id) {
            pushUndoEntry({ type: 'create_node', nodeId: saved.id });
          }

          if (modalMode === 'paper' && runAutopilot && navigator.onLine && saved?.id) {
            setToast({
              message: 'Paper added — researching internet refs & building verified Sandbox IDE...',
              type: 'success',
            });
            fetch(`${API}/workspaces/${workspaceId}/sandbox/autopilot`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json', ...getLLMHeaders() },
              body: JSON.stringify({ node_id: saved.id }),
            })
              .then((r) => (r.ok ? r.json() : null))
              .then(async (autoRes) => {
                if (autoRes) {
                  await refreshGraph(workspaceId);
                  await fetchAgentData();
                  setSidebarTab('activity');
                  setToast({
                    message: `Sandbox demo built & linked! Review ${autoRes.queued_suggestions || 0} related discoveries in Activity.`,
                    type: 'success',
                  });
                }
              })
              .catch(() => {});
          } else if (url && nodes.length > 0 && navigator.onLine && saved?.id) {
            fetch(`${API}/workspaces/${workspaceId}/nodes/${saved.id}/auto-connect`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json', ...getLLMHeaders() },
              body: JSON.stringify({ auto_approve: false }),
            })
              .then((r) => (r.ok ? r.json() : null))
              .then((linkRes) => {
                if (linkRes?.log_id) {
                  fetchAgentData();
                  setSidebarTab('activity');
                  setToast({
                    message: `AI proposed linking this URL node (${linkRes.edge_label}) — review in Activity.`,
                    type: 'success',
                  });
                }
              })
              .catch(() => {});
          }
        } catch {
          const tempId = `offline_${Date.now()}`;
          setNodes((nds) => [...nds, formatNode({ id: tempId, ...nodePayload })]);
          queueOfflineMutation(workspaceId, { op: 'create_node', payload: nodePayload });
          setToast({ message: 'Saved node offline — will sync when online.', type: 'success' });
        }
      }
      setModalMode(null);
    } catch {
      setToast({ message: 'Request failed. Please ensure the backend server is running.', type: 'error' });
    } finally {
      setIsModalSubmitting(false);
    }
  };

  const handleSendChat = async (e) => {
    e?.preventDefault?.();
    const promptText = chatInput.trim();
    if (!promptText || !workspaceId || isChatSending) return;
    if (isListening && recognitionRef.current) {
      recognitionRef.current.stop();
      setIsListening(false);
    }
    const controller = new AbortController();
    chatAbortRef.current = controller;
    setIsChatSending(true);
    try {
      const res = await fetch(`${API}/workspaces/${workspaceId}/agents/dispatch`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...getLLMHeaders() },
        signal: controller.signal,
        body: JSON.stringify({
          goal: promptText,
          auto_approve: Boolean(chatAutoApprove),
          selected_node_id: selectedNode?.id || null,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data?.error) {
        setToast({ message: data?.error || data?.detail || 'AI chat request failed.', type: 'error' });
        return;
      }
      setChatInput('');
      await refreshGraph(workspaceId);
      await fetchAgentData();
      if (data.proposed_count > 0 && !chatAutoApprove) {
        setToast({
          message: `Assistant prepared ${data.proposed_count} change(s) for review.`,
          type: 'success',
        });
      }
    } catch (err) {
      if (err?.name === 'AbortError') {
        setToast({ message: 'Stopped assistant run.', type: 'success' });
      } else {
        setToast({ message: 'Could not reach AI agent endpoint.', type: 'error' });
      }
    } finally {
      chatAbortRef.current = null;
      setIsChatSending(false);
    }
  };

  const handleStopChat = () => {
    if (chatAbortRef.current) {
      chatAbortRef.current.abort();
      chatAbortRef.current = null;
    }
  };

  const toggleVoiceInput = () => {
    if (!supportsVoice) return;
    if (isListening && recognitionRef.current) {
      recognitionRef.current.stop();
      setIsListening(false);
      return;
    }
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    const rec = new SpeechRec();
    rec.lang = 'en-US';
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    rec.onresult = (event) => {
      const transcript = event.results?.[0]?.[0]?.transcript || '';
      if (transcript) {
        setChatInput((prev) => (prev ? `${prev.trim()} ${transcript}` : transcript));
      }
    };
    rec.onerror = () => setIsListening(false);
    rec.onend = () => setIsListening(false);
    recognitionRef.current = rec;
    setIsListening(true);
    rec.start();
  };

  useEffect(() => {
    setIsEditingNode(false);
    setShowInspectorOrganize(false);
    if (selectedNode) {
      setEditTitle(selectedNode.data?.title || '');
      setEditUrl(selectedNode.data?.url || '');
      setEditContent(selectedNode.data?.content || '');
      setEditMetadata(selectedNode.data?.metadata || '{}');
    }
  }, [selectedNode]);

  const handleSaveInspectorEdits = async (e) => {
    e.preventDefault();
    if (!selectedNode || isSavingNode) return;
    setIsSavingNode(true);
    try {
      await patchNode(selectedNode.id, {
        title: editTitle.trim() || selectedNode.data?.title,
        url: editUrl.trim(),
        content: editContent,
        metadata_json: editMetadata.trim() || '{}',
      });
      setIsEditingNode(false);
      setToast({ message: 'Saved node code, parameters, and details.', type: 'success' });
    } finally {
      setIsSavingNode(false);
    }
  };

  // Update node tags, group_id, or metadata comments via PATCH /nodes/{id} (with offline queue)
  const patchNode = async (nodeId, payload) => {
    try {
      if (!navigator.onLine) throw new Error('offline');
      const res = await fetch(`${API}/nodes/${nodeId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error('Update failed');
      const updated = await res.json();
      const formatted = formatNode(updated);
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? formatted : n)));
      setSelectedNode((prev) => (prev?.id === nodeId ? formatted : prev));
    } catch {
      if (!navigator.onLine && workspaceId) {
        queueOfflineMutation(workspaceId, { op: 'patch_node', nodeId, payload });
        setNodes((nds) =>
          nds.map((n) => {
            if (n.id !== nodeId) return n;
            const nextMeta = payload.metadata_json ?? n.data.metadata;
            const metaObj = tryParseJsonObject(nextMeta) || {};
            return {
              ...n,
              data: {
                ...n.data,
                tags: payload.tags_json ? tryParseJsonArray(payload.tags_json) : n.data.tags,
                groupId: 'group_id' in payload ? payload.group_id || '' : n.data.groupId,
                metadata: nextMeta,
                commentsCount: Array.isArray(metaObj.comments) ? metaObj.comments.length : n.data.commentsCount,
              },
            };
          })
        );
        setToast({ message: 'Update queued offline.', type: 'success' });
      } else {
        setToast({ message: 'Failed to update node.', type: 'error' });
      }
    }
  };

  const handleAddTag = async (e) => {
    e.preventDefault();
    if (!selectedNode) return;
    const tag = newTagInput.trim().replace(/^#/, '');
    if (!tag) return;
    const existing = selectedNode.data?.tags || [];
    if (existing.includes(tag)) {
      setNewTagInput('');
      return;
    }
    setNewTagInput('');
    await patchNode(selectedNode.id, { tags_json: JSON.stringify([...existing, tag]) });
  };

  const handleRemoveTag = async (tagToRemove) => {
    if (!selectedNode) return;
    const nextTags = (selectedNode.data?.tags || []).filter((t) => t !== tagToRemove);
    await patchNode(selectedNode.id, { tags_json: JSON.stringify(nextTags) });
  };

  const handleGroupChange = async (nextGroupId) => {
    if (!selectedNode) return;
    await patchNode(selectedNode.id, { group_id: nextGroupId || null });
  };

  const handleAddComment = async (e) => {
    e.preventDefault();
    if (!selectedNode) return;
    const text = newCommentInput.trim();
    if (!text) return;
    const existingMeta = tryParseJsonObject(selectedNode.data?.metadata) || {};
    const existingComments = Array.isArray(existingMeta.comments) ? existingMeta.comments : [];
    const nextMeta = {
      ...existingMeta,
      comments: [
        ...existingComments,
        {
          id: `${Date.now()}`,
          text,
          createdAt: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
        },
      ],
    };
    setNewCommentInput('');
    await patchNode(selectedNode.id, { metadata_json: JSON.stringify(nextMeta) });
  };

  const handleSpawnAgent = async (e) => {
    e.preventDefault();
    if (!newAgentName.trim() || !newAgentRole.trim()) return;
    try {
      const res = await fetch(`${API}/agents`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: newAgentName.trim(), role: newAgentRole.trim() }),
      });
      if (!res.ok) throw new Error('Spawn failed');
      setNewAgentName('');
      setNewAgentRole('');
      await fetchAgentData();
      setToast({ message: 'Specialist agent spawned.', type: 'success' });
    } catch {
      setToast({ message: 'Could not spawn specialist agent.', type: 'error' });
    }
  };

  const handleRateAgent = async (agentId, delta) => {
    try {
      const res = await fetch(`${API}/agents/${agentId}/rate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ delta }),
      });
      const data = await res.json();
      await fetchAgentData();
      if (data.auto_retired) {
        setToast({
          message: `${data.name} dropped below 0.6 and was automatically retired.`,
          type: 'error',
        });
      }
    } catch {
      setToast({ message: 'Failed to rate agent.', type: 'error' });
    }
  };

  const handleToggleAgentActive = async (agent) => {
    const endpoint = agent.is_active ? 'retire' : 'reactivate';
    try {
      await fetch(`${API}/agents/${agent.id}/${endpoint}`, { method: 'PATCH' });
      await fetchAgentData();
    } catch {
      setToast({ message: 'Failed to update agent status.', type: 'error' });
    }
  };

  const handlePauseResumeAgent = async (agent) => {
    const endpoint = agent.status === 'paused' ? 'resume' : 'pause';
    try {
      await fetch(`${API}/agents/${agent.id}/${endpoint}`, { method: 'POST' });
      await fetchAgentData();
    } catch {
      setToast({ message: 'Failed to pause/resume agent.', type: 'error' });
    }
  };

  const handleShareWorkspace = async (refresh = false) => {
    if (!workspaceId) return;
    if (refresh) setIsRefreshingShare(true);
    try {
      const token = localStorage.getItem('rg_token');
      const headers = { 'Content-Type': 'application/json' };
      if (token) headers.Authorization = `Bearer ${token}`;

      const shareRes = await fetch(`${API}/workspaces/${workspaceId}/share`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ role: 'snapshot', refresh: Boolean(refresh) }),
      });
      if (!shareRes.ok) throw new Error('Share failed');
      const data = await shareRes.json();
      const url = `${window.location.origin}/share/${data.share_token}`;
      setShareUrl(url);
      setShareMeta({
        nodeCount: data.snapshot_node_count ?? nodes.length,
        logCount: data.snapshot_log_count ?? logs.length,
        createdAt: data.created_at,
      });
      setIsShareOpen(true);
      await navigator.clipboard?.writeText(url).catch(() => {});
      if (refresh) {
        setToast({ message: 'Created a fresh snapshot link and copied it!', type: 'success' });
      }
    } catch {
      setToast({ message: 'Could not create share snapshot.', type: 'error' });
    } finally {
      if (refresh) setIsRefreshingShare(false);
    }
  };

  const handleSuggestNext = async () => {
    if (!workspaceId || isSuggesting) return;
    setIsSuggesting(true);
    try {
      const res = await fetch(`${API}/workspaces/${workspaceId}/agents/suggest-next`, {
        method: 'POST',
        headers: { ...getLLMHeaders() },
      });
      const data = await res.json();
      setNextSuggestions(data);
    } catch {
      setToast({ message: 'Failed to suggest next experiments.', type: 'error' });
    } finally {
      setIsSuggesting(false);
    }
  };

  const handleOpenTimeline = async () => {
    if (!workspaceId) return;
    try {
      const res = await fetch(`${API}/workspaces/${workspaceId}/timeline`);
      const data = await res.json();
      setTimelineData(data);
      setTimelineStep(data.nodes?.length || 0);
      setIsPlayingTimeline(false);
    } catch {
      setToast({ message: 'Failed to load evolution timeline.', type: 'error' });
    }
  };

  const focusNodeOnCanvas = (node) => {
    setViewMode('graph');
    setSelectedNode(node);
    if (rfInstance) {
      rfInstance.setCenter(node.position.x + 110, node.position.y + 50, {
        zoom: 1.15,
        duration: 350,
      });
    }
  };

  // Approve, Reject, or Redirect a pending agent action
  const handleDecision = async (logId, decision, feedback = '') => {
    if (pendingLogId !== null) return;
    setPendingLogId(logId);
    try {
      const res = await fetch(`${API}/logs/${logId}/decision`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...getLLMHeaders() },
        body: JSON.stringify({ decision, feedback }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setToast({ message: data?.detail || 'Action failed to execute.', type: 'error' });
        await fetchAgentData();
        return;
      }
      setRedirectLogId(null);
      setRedirectFeedback('');
      await refreshGraph(workspaceId);
      await fetchAgentData();
    } catch {
      setToast({ message: 'Failed to submit decision. Please try again.', type: 'error' });
    } finally {
      setPendingLogId(null);
    }
  };

  const handleApproveAll = async () => {
    if (!workspaceId || pendingLogId !== null) return;
    setPendingLogId('all');
    try {
      const res = await fetch(`${API}/workspaces/${workspaceId}/logs/approve-all`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...getLLMHeaders() },
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setToast({ message: data?.detail || 'Approve all failed.', type: 'error' });
        return;
      }
      await refreshGraph(workspaceId);
      await fetchAgentData();
      if (Array.isArray(data.errors) && data.errors.length > 0) {
        setToast({
          message: `Applied ${data.approved_count || 0} action(s), ${data.errors.length} failed: ${data.errors[0]?.error || 'Execution error'}`,
          type: 'error',
        });
      } else {
        setToast({
          message: `Approved and executed ${data.approved_count || 0} action(s).`,
          type: 'success',
        });
      }
    } catch {
      setToast({ message: 'Failed to approve all actions.', type: 'error' });
    } finally {
      setPendingLogId(null);
    }
  };

  const handleRejectAll = async () => {
    if (!workspaceId || pendingLogId !== null) return;
    setPendingLogId('reject_all');
    try {
      const res = await fetch(`${API}/workspaces/${workspaceId}/logs/reject-all`, {
        method: 'POST',
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setToast({ message: data?.detail || 'Reject all failed.', type: 'error' });
        return;
      }
      await refreshGraph(workspaceId);
      await fetchAgentData();
      setToast({
        message: `Dismissed ${data.rejected_count || 0} pending action(s).`,
        type: 'success',
      });
    } catch {
      setToast({ message: 'Failed to reject pending actions.', type: 'error' });
    } finally {
      setPendingLogId(null);
    }
  };

  // Workflow 1: Trigger Reader & Clusterer Agents via configured LLM
  const runAnalyze = async () => {
    if (!workspaceId || isAnalyzing) return;
    setIsAnalyzing(true);
    try {
      const res = await fetch(`${API}/workspaces/${workspaceId}/agents/analyze`, {
        method: 'POST',
        headers: { ...getLLMHeaders() },
      });
      const data = await res.json();
      if (data.error) {
        setToast({ message: data.error, type: 'error' });
        return;
      }
      await refreshGraph(workspaceId);
      await fetchAgentData();
    } catch {
      setToast({ message: 'Analyze request failed. Please check the backend connection.', type: 'error' });
    } finally {
      setIsAnalyzing(false);
    }
  };

  // Edge-aware, dimension-safe DAG Auto-Layout: never overlaps regardless of card height/width
  const autoLayout = async () => {
    if (nodes.length === 0 || isTidyingLayout) return;
    setIsTidyingLayout(true);
    try {
      const rfNodes = rfInstance?.getNodes?.() || nodes;
      const dimMap = new Map();
      rfNodes.forEach((rn) => {
        const w = Number(rn.measured?.width || rn.width || 290);
        const h = Number(rn.measured?.height || rn.height || 200);
        dimMap.set(rn.id, { w: Math.max(240, w), h: Math.max(120, h) });
      });

      const nodeMap = new Map(nodes.map((n) => [n.id, n]));
      const incoming = new Map(nodes.map((n) => [n.id, []]));
      const outgoing = new Map(nodes.map((n) => [n.id, []]));

      edges.forEach((edge) => {
        if (edge.source !== edge.target && nodeMap.has(edge.source) && nodeMap.has(edge.target)) {
          incoming.get(edge.target).push(edge.source);
          outgoing.get(edge.source).push(edge.target);
        }
      });

      const layerById = new Map();
      const queue = [];
      nodes.forEach((n) => {
        if ((incoming.get(n.id) || []).length === 0) {
          layerById.set(n.id, 0);
          queue.push(n.id);
        }
      });

      if (queue.length === 0 && nodes.length > 0) {
        layerById.set(nodes[0].id, 0);
        queue.push(nodes[0].id);
      }

      const maxDepth = Math.max(nodes.length + 2, 12);
      let steps = 0;
      const maxSteps = nodes.length * nodes.length + 16;
      while (queue.length > 0 && steps < maxSteps) {
        steps += 1;
        const cur = queue.shift();
        const curLayer = layerById.get(cur) || 0;
        (outgoing.get(cur) || []).forEach((nxt) => {
          const prevLayer = layerById.get(nxt);
          const nextLayer = Math.min(curLayer + 1, maxDepth);
          if (prevLayer === undefined || (nextLayer > prevLayer && nextLayer <= nodes.length)) {
            layerById.set(nxt, nextLayer);
            queue.push(nxt);
          }
        });
      }

      const layerBuckets = new Map();
      nodes.forEach((node) => {
        const layer = layerById.has(node.id)
          ? layerById.get(node.id)
          : Math.max(0, LAYOUT_GROUP_ORDER.findIndex((types) => types.includes(node.data?.type || 'note')));
        if (!layerBuckets.has(layer)) layerBuckets.set(layer, []);
        layerBuckets.get(layer).push(node);
      });

      const sortedCols = Array.from(layerBuckets.keys()).sort((a, b) => a - b);
      const updates = [];
      const placedY = new Map();
      const gapX = 96;
      const gapY = 44;
      let curX = 100;

      sortedCols.forEach((colIdx) => {
        const colNodes = [...(layerBuckets.get(colIdx) || [])];
        // Sort nodes within column by average parent Y to keep branches untangled
        colNodes.sort((a, b) => {
          const avgParentY = (node) => {
            const parents = (incoming.get(node.id) || []).filter((pid) => placedY.has(pid));
            if (parents.length === 0) return Number(node.position?.y || 0);
            return parents.reduce((sum, pid) => sum + placedY.get(pid), 0) / parents.length;
          };
          return avgParentY(a) - avgParentY(b);
        });

        let maxColW = 280;
        let curY = 80;
        colNodes.forEach((node) => {
          const { w, h } = dimMap.get(node.id) || { w: 290, h: 200 };
          maxColW = Math.max(maxColW, w);
          updates.push({
            id: node.id,
            pos_x: Math.round(curX),
            pos_y: Math.round(curY),
          });
          placedY.set(node.id, curY + h / 2);
          curY += h + gapY;
        });

        curX += maxColW + gapX;
      });

      const posMap = new Map(updates.map((u) => [u.id, { x: u.pos_x, y: u.pos_y }]));
      setNodes((nds) =>
        nds.map((node) => {
          const nextPos = posMap.get(node.id);
          return nextPos ? { ...node, position: nextPos } : node;
        })
      );

      await Promise.all(
        updates.map((u) =>
          fetch(`${API}/nodes/${u.id}/position`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ pos_x: u.pos_x, pos_y: u.pos_y }),
          })
        )
      );

      rfInstance?.fitView({ padding: 0.18, duration: 280 });
    } catch {
      setToast({ message: 'Failed to save auto-layout positions.', type: 'error' });
    } finally {
      setIsTidyingLayout(false);
    }
  };

  // 1-Click "New Demo" reset
  const resetDemo = async () => {
    if (isResettingDemo) return;
    setIsResettingDemo(true);
    try {
      const wsRes = await fetch(`${API}/workspaces`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...getOptionalAuthHeaders() },
        body: JSON.stringify({ name: 'SMOTE Research Workspace' }),
      });
      const ws = await wsRes.json();
      const newWsId = ws.id;
      localStorage.setItem('rg_workspace_id', newWsId);

      await Promise.all([
        fetch(`${API}/nodes`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            workspace_id: newWsId,
            type: 'paper',
            title: 'SMOTE: Synthetic Minority Over-sampling Technique',
            content: '',
            pos_x: 120,
            pos_y: 120,
          }),
        }),
        fetch(`${API}/nodes`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            workspace_id: newWsId,
            type: 'question',
            title: 'Does SMOTE beat class-weighted Decision Trees on Pima Diabetes?',
            content: '',
            pos_x: 460,
            pos_y: 120,
          }),
        }),
      ]);

      setSelectedNode(null);
      setSearchQuery('');
      setSidebarTab('activity');
      setWorkspaceId(newWsId);

      const [agentsRes, logsRes] = await Promise.all([
        fetch(`${API}/agents`),
        fetch(`${API}/workspaces/${newWsId}/logs`),
      ]);
      setAgents(await agentsRes.json());
      setLogs(await logsRes.json());
      await refreshGraph(newWsId);

      rfInstance?.fitView({ padding: 0.25, duration: 250 });
      setToast({ message: 'Fresh SMOTE demo workspace ready', type: 'success' });
    } catch {
      setToast({ message: 'Failed to reset demo workspace.', type: 'error' });
    } finally {
      setIsResettingDemo(false);
    }
  };

  // Workflow 3B: Export workspace as Markdown report
  const exportWorkspace = async () => {
    if (!workspaceId) return;
    const res = await fetch(`${API}/workspaces/${workspaceId}/export`);
    const markdown = await res.text();
    const blob = new Blob([markdown], { type: 'text/markdown' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'researchgraph-report.md';
    a.click();
    URL.revokeObjectURL(url);
  };

  const normalizedQuery = searchQuery.trim().toLowerCase();

  const groupNodes = useMemo(
    () => nodes.filter((n) => n.data?.type === 'group'),
    [nodes]
  );

  const paperNodes = useMemo(
    () => nodes.filter((n) => n.data?.type === 'paper'),
    [nodes]
  );

  const handleLogSandboxResult = useCallback(
    async ({ file, entryFile, stdout, stderr, exitCode, exit_code, duration_ms, sandboxNodeId: payloadSandboxNodeId }) => {
      if (!workspaceId) return false;
      const scriptName = file || entryFile || 'main.py';
      const codeStatus = exitCode ?? exit_code ?? 0;
      const trimmedStdout = (stdout || '').trim().slice(0, 1200);
      const trimmedStderr = (stderr || '').trim().slice(0, 400);
      const durationNote =
        typeof duration_ms === 'number' ? ` · ${duration_ms}ms` : '';

      const contentParts = [
        `Script: ${scriptName} (exit code ${codeStatus}${durationNote})`,
        trimmedStdout ? `\nStdout:\n${trimmedStdout}` : '',
        !trimmedStdout && trimmedStderr ? `\nStderr:\n${trimmedStderr}` : '',
      ].filter(Boolean);

      const pos_x = Math.floor(Math.random() * 400) + 120;
      const pos_y = Math.floor(Math.random() * 280) + 80;

      const nodePayload = {
        workspace_id: workspaceId,
        type: 'result',
        title: `Sandbox Run: ${scriptName} (exit ${codeStatus})`,
        url: '',
        content: contentParts.join('\n'),
        tags_json: JSON.stringify(['sandbox', codeStatus === 0 ? 'passed' : 'failed']),
        metadata_json: JSON.stringify({
          source: 'sandbox_ide',
          script: scriptName,
          exit_code: codeStatus,
          ...(typeof duration_ms === 'number' ? { duration_ms } : {}),
        }),
        pos_x,
        pos_y,
      };

      try {
        const res = await fetch(`${API}/nodes`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...getOptionalAuthHeaders() },
          body: JSON.stringify(nodePayload),
        });
        if (!res.ok) throw new Error('Failed to create result node');
        const created = await res.json().catch(() => null);
        const sourceSandboxId = payloadSandboxNodeId || sandboxNodeId;
        if (created?.id && sourceSandboxId) {
          await fetch(`${API}/edges`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...getOptionalAuthHeaders() },
            body: JSON.stringify({
              workspace_id: workspaceId,
              source_id: sourceSandboxId,
              target_id: created.id,
              label: 'produced',
            }),
          }).catch(() => {});
        }
        await refreshGraph(workspaceId);
        setToast({
          message: `Logged "${scriptName}" execution result to the graph.`,
          type: 'success',
        });
        return true;
      } catch {
        setToast({
          message: 'Failed to log sandbox result to the graph.',
          type: 'error',
        });
        return false;
      }
    },
    [workspaceId, sandboxNodeId, refreshGraph]
  );

  const groupTitleMap = useMemo(
    () => new Map(groupNodes.map((g) => [g.id, g.data?.title || 'Group'])),
    [groupNodes]
  );

  const allTags = useMemo(() => {
    const tagSet = new Set();
    nodes.forEach((n) => {
      (n.data?.tags || []).forEach((t) => tagSet.add(t));
    });
    return Array.from(tagSet);
  }, [nodes]);

  const nodeMatchesSearch = useCallback(
    (node) => {
      if (!normalizedQuery) return true;
      const title = (node.data?.title || '').toLowerCase();
      const type = (node.data?.type || '').toLowerCase();
      const content = (node.data?.content || '').toLowerCase();
      const tags = (node.data?.tags || []).join(' ').toLowerCase();
      return (
        title.includes(normalizedQuery) ||
        type.includes(normalizedQuery) ||
        content.includes(normalizedQuery) ||
        tags.includes(normalizedQuery)
      );
    },
    [normalizedQuery]
  );

  const searchMatches = useMemo(
    () => (normalizedQuery ? nodes.filter(nodeMatchesSearch) : []),
    [nodes, normalizedQuery, nodeMatchesSearch]
  );

  const nodeMatchesTopic = useCallback(
    (node) => {
      if (viewMode !== 'topic' || !topicFilter) return true;
      if (topicFilter.startsWith('group:')) {
        const gId = topicFilter.slice(6);
        return node.id === gId || node.data?.groupId === gId;
      }
      if (topicFilter.startsWith('tag:')) {
        const tag = topicFilter.slice(4);
        return (node.data?.tags || []).includes(tag);
      }
      return true;
    },
    [viewMode, topicFilter]
  );

  const timelineVisibleIds = useMemo(() => {
    if (!timelineData) return null;
    return new Set((timelineData.nodes || []).slice(0, timelineStep).map((n) => n.id));
  }, [timelineData, timelineStep]);

  const pendingLogsList = useMemo(
    () =>
      [...logs]
        .filter((l) => l.approval_status === 'pending')
        .sort((a, b) => Number(a.id) - Number(b.id)),
    [logs]
  );

  const pendingCanvasGraph = useMemo(() => {
    const virtualNodes = [];
    const virtualEdges = [];
    const nodeLogOverrides = new Map();
    const refToVirtualId = new Map();

    const maxY = nodes.reduce((acc, n) => Math.max(acc, Number(n.position?.y || 0)), 80);
    let fallbackIdx = 0;

    pendingLogsList.forEach((log) => {
      const payload = tryParseJsonObject(log.payload_json) || {};
      const tool = payload.tool;
      const args = payload.args || {};

      if (tool === 'create_node') {
        const vId = `pending_node_${log.id}`;
        const rawRef = String(args.ref || '').trim().replace(/^\$/, '');
        if (rawRef) {
          refToVirtualId.set(rawRef, vId);
          refToVirtualId.set(`$${rawRef}`, vId);
        }

        const rawTarget = String(args.connect_to_id || '').trim();
        const targetKey = rawTarget.replace(/^\$/, '');
        const resolvedParentId =
          refToVirtualId.get(rawTarget) ||
          refToVirtualId.get(targetKey) ||
          (nodes.some((n) => n.id === rawTarget) ? rawTarget : '');

        let px = 100 + (fallbackIdx % 3) * 340;
        let py = maxY + 255 + Math.floor(fallbackIdx / 3) * 255;
        const occupied = [...nodes, ...virtualNodes];
        const isFreeSpot = (cx, cy) =>
          cx >= 60 &&
          cy >= 60 &&
          !occupied.some(
            (other) =>
              Math.abs(Number(other.position?.x || 0) - cx) < 310 &&
              Math.abs(Number(other.position?.y || 0) - cy) < 235
          );

        if (resolvedParentId) {
          const parentReal = nodes.find((n) => n.id === resolvedParentId);
          const parentVirt = virtualNodes.find((n) => n.id === resolvedParentId);
          const basePos = parentReal?.position || parentVirt?.position;
          if (basePos) {
            const bx = Number(basePos.x);
            const by = Number(basePos.y);
            const candidates = [];
            for (let col = 0; col <= 5; col += 1) {
              for (let row = -2; row <= 4; row += 1) {
                if (col === 0 && row === 0) continue;
                candidates.push([bx + col * 340, by + row * 235]);
              }
            }
            candidates.sort((a, b) => {
              const score = ([cx, cy]) => {
                const dist = (cx - bx) ** 2 + (cy - by) ** 2;
                const leftCornerPenalty = cx < 420 && cy > maxY - 120 ? 500000 : 0;
                const belowGraphPenalty = cy > maxY + 40 ? 250000 : 0;
                return dist + leftCornerPenalty + belowGraphPenalty;
              };
              return score(a) - score(b);
            });
            const free = candidates.find(([cx, cy]) => isFreeSpot(cx, cy));
            if (free) {
              [px, py] = free;
            } else {
              px = Math.max(80, bx + 340);
              py = maxY + 245 + fallbackIdx * 245;
            }
          }
        } else if (!isFreeSpot(px, py)) {
          px = 100 + fallbackIdx * 340;
          py = maxY + 245;
        }
        fallbackIdx += 1;

        virtualNodes.push({
          id: vId,
          type: 'research',
          position: { x: px, y: py },
          ...(virtualMeasured[vId] ? { measured: virtualMeasured[vId] } : {}),
          draggable: false,
          data: {
            type: String(args.type || 'note').toLowerCase(),
            title: args.title || formatFriendlyActionTitle(log),
            url: args.url || '',
            content: args.content || log.reasoning || '',
            tags: Array.isArray(args.tags) ? args.tags : [],
            metadata: JSON.stringify({ pending_log_id: log.id }),
            isPendingApproval: true,
            isApprovalBusy: pendingLogId !== null,
            onApprovePending: () => handleDecision(log.id, 'approved'),
            onRejectPending: () => handleDecision(log.id, 'rejected'),
          },
        });

        if (resolvedParentId) {
          virtualEdges.push({
            id: `pending_edge_${log.id}`,
            source: resolvedParentId,
            target: vId,
            label: args.edge_label || 'relates_to',
            data: { isPendingReview: true, isAiSuggested: true },
          });
        }
      } else if (tool === 'connect_nodes') {
        const srcRaw = String(args.source_id || '').trim();
        const tgtRaw = String(args.target_id || '').trim();
        const srcId = refToVirtualId.get(srcRaw) || refToVirtualId.get(srcRaw.replace(/^\$/, '')) || srcRaw;
        const tgtId = refToVirtualId.get(tgtRaw) || refToVirtualId.get(tgtRaw.replace(/^\$/, '')) || tgtRaw;
        if (srcId && tgtId) {
          virtualEdges.push({
            id: `pending_edge_conn_${log.id}`,
            source: srcId,
            target: tgtId,
            label: args.label || 'relates_to',
            data: { isPendingReview: true, isAiSuggested: true },
          });
        }
      } else if (log.node_id) {
        nodeLogOverrides.set(log.node_id, log);
      } else if (args.node_id || args.paper_node_id) {
        const targetId = String(args.node_id || args.paper_node_id).replace(/^\$/, '');
        const resolvedId = refToVirtualId.get(targetId) || targetId;
        if (resolvedId) nodeLogOverrides.set(resolvedId, log);
      }
    });

    return { virtualNodes, virtualEdges, nodeLogOverrides };
  }, [pendingLogsList, nodes, pendingLogId, virtualMeasured]);

  const prevVirtualFitRef = useRef(0);
  useEffect(() => {
    const vNodes = pendingCanvasGraph.virtualNodes;
    const count = vNodes.length;
    const allMeasured = count > 0 && vNodes.every((vn) => vn.measured?.height > 0);
    if (allMeasured && count > prevVirtualFitRef.current && rfInstance?.fitView) {
      const id = window.setTimeout(() => {
        try {
          rfInstance.fitView({ padding: 0.16, duration: 260 });
        } catch {
          // ignore viewport fit failures
        }
      }, 60);
      prevVirtualFitRef.current = count;
      return () => window.clearTimeout(id);
    }
    if (count === 0) {
      prevVirtualFitRef.current = 0;
    }
  }, [pendingCanvasGraph.virtualNodes, rfInstance]);

  const displayedNodes = useMemo(() => {
    const base = nodes.map((node) => {
      const groupTitle = node.data?.groupId ? groupTitleMap.get(node.data.groupId) || '' : '';
      const matches = nodeMatchesSearch(node) && nodeMatchesTopic(node);
      const hiddenByTimeline = timelineVisibleIds ? !timelineVisibleIds.has(node.id) : false;
      const pendingLog = pendingCanvasGraph.nodeLogOverrides.get(node.id);
      return {
        ...node,
        hidden: hiddenByTimeline,
        data: {
          ...node.data,
          groupTitle,
          ...(pendingLog
            ? {
                isPendingApproval: true,
                isApprovalBusy: pendingLogId !== null,
                onApprovePending: () => handleDecision(pendingLog.id, 'approved'),
                onRejectPending: () => handleDecision(pendingLog.id, 'rejected'),
              }
            : {}),
        },
        className: normalizedQuery && matches ? 'rg-node-match' : undefined,
        style: {
          ...node.style,
          opacity: matches ? 1 : 0.2,
          transition: 'opacity 150ms ease',
        },
      };
    });
    return [...base, ...pendingCanvasGraph.virtualNodes];
  }, [nodes, pendingCanvasGraph, pendingLogId, groupTitleMap, normalizedQuery, nodeMatchesSearch, nodeMatchesTopic, timelineVisibleIds]);

  const displayedEdges = useMemo(() => {
    const isDark = theme === 'dark';
    const selectedId = selectedNode?.id || null;
    return [...edges, ...pendingCanvasGraph.virtualEdges].map((edge) => {
      const isPendingReview = Boolean(edge.data?.isPendingReview);
      const isAi = Boolean(edge.data?.isAiSuggested);
      const isConnectedToSelected =
        Boolean(selectedId) && (edge.source === selectedId || edge.target === selectedId);
      const strokeColor = isPendingReview
        ? '#15803D'
        : isConnectedToSelected
          ? isDark
            ? '#818CF8'
            : '#4F46E5'
          : isDark
            ? '#52525B'
            : '#A1A1AA';
      const hiddenByTimeline = timelineVisibleIds
        ? !timelineVisibleIds.has(edge.source) || !timelineVisibleIds.has(edge.target)
        : false;
      const semanticLabel = formatEdgeLabel(edge.label);
      return {
        ...edge,
        label: isPendingReview ? `Proposed · ${semanticLabel}` : semanticLabel,
        hidden: hiddenByTimeline,
        type: 'smoothstep',
        animated: isConnectedToSelected || isPendingReview,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          width: 14,
          height: 14,
          color: strokeColor,
        },
        style: {
          stroke: strokeColor,
          strokeWidth: isPendingReview || isConnectedToSelected ? 2 : 1.5,
          ...(isPendingReview || (isAi && !isConnectedToSelected) ? { strokeDasharray: '5 4' } : {}),
        },
        labelBgStyle: {
          fill: isPendingReview ? (isDark ? '#052E16' : '#F0FDF4') : isDark ? '#121216' : '#FFFFFF',
          stroke: isPendingReview
            ? '#15803D'
            : isConnectedToSelected
              ? isDark
                ? '#4F46E5'
                : '#C7D2FE'
              : isDark
                ? '#27272A'
                : '#E4E4E7',
          strokeWidth: 1,
        },
        labelBgPadding: [7, 3],
        labelBgBorderRadius: 6,
        labelStyle: {
          fontFamily: 'Inter, sans-serif',
          fontSize: 11,
          fontWeight: 500,
          fill: isConnectedToSelected
            ? isDark
              ? '#C7D2FE'
              : '#4338CA'
            : isDark
              ? '#A1A1AA'
              : '#71717A',
        },
      };
    });
  }, [edges, pendingCanvasGraph, theme, timelineVisibleIds, selectedNode]);

  const pendingCount = useMemo(
    () => logs.filter((log) => log.approval_status === 'pending').length,
    [logs]
  );
  const hasPendingApproval = pendingCount > 0;

  const inspectorType = selectedNode?.data?.type || 'note';
  const inspectorStyle = selectedNode ? getNodeTypeStyle(inspectorType) : null;
  const inspectorDetails = selectedNode
    ? extractInspectorDetails(selectedNode.data?.content, selectedNode.data?.metadata)
    : null;

  const getStatusClass = (status) => {
    if (status === 'working') return 'rg-status-pill rg-status-working';
    if (status === 'waiting_approval') return 'rg-status-pill rg-status-waiting';
    return 'rg-status-pill rg-status-idle';
  };

  const getLogPillClass = (approvalStatus) => {
    if (approvalStatus === 'pending') return 'rg-log-pill rg-log-pill-pending';
    if (approvalStatus === 'approved') return 'rg-log-pill rg-log-pill-approved';
    if (approvalStatus === 'rejected') return 'rg-log-pill rg-log-pill-rejected';
    return 'rg-log-pill rg-log-pill-default';
  };

  return (
    <div className="rg-shell">
      {/* Top Bar */}
      <header className="rg-topbar">
        <div className="rg-topbar-group">
          <Link
            to={getStoredAuth().token ? '/dashboard' : '/'}
            className="rg-brand rg-brand-link"
            title={getStoredAuth().token ? 'Go to Your Workspaces' : 'ResearchGraph Home'}
          >
            <BrandMark size={22} />
            <span>ResearchGraph</span>
          </Link>
          <Link
            to="/dashboard"
            className="rg-back-link"
            title="Back to Workspaces"
          >
            <ArrowLeft size={14} strokeWidth={1.6} />
            <span>Workspaces</span>
          </Link>
          <span className="rg-divider" aria-hidden="true" />

          <div className="rg-topbar-dropdown">
            <button
              type="button"
              className="rg-btn rg-btn-secondary"
              onClick={() => setOpenTopMenu((prev) => (prev === 'add' ? null : 'add'))}
              aria-expanded={openTopMenu === 'add'}
            >
              <Plus size={15} strokeWidth={1.6} />
              <span>Add</span>
              <ChevronDown size={13} strokeWidth={1.6} />
            </button>
            {openTopMenu === 'add' && (
              <div className="rg-topbar-menu is-left" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    setModalMode('paper');
                  }}
                >
                  <FileText size={15} strokeWidth={1.6} />
                  <span>Paper</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    setModalMode('question');
                  }}
                >
                  <HelpCircle size={15} strokeWidth={1.6} />
                  <span>Question</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    setModalMode('note');
                  }}
                >
                  <StickyNote size={15} strokeWidth={1.6} />
                  <span>Note</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    setModalMode('group');
                  }}
                >
                  <FolderPlus size={15} strokeWidth={1.6} />
                  <span>Group</span>
                </button>
              </div>
            )}
          </div>

          <div className="rg-search-wrap" style={{ position: 'relative' }}>
            <Search size={14} strokeWidth={1.6} className="rg-search-icon" aria-hidden="true" />
            <input
              type="text"
              className="rg-search-input"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search"
              aria-label="Search nodes"
            />
            {searchQuery && (
              <button
                type="button"
                className="rg-search-clear"
                onClick={() => setSearchQuery('')}
                aria-label="Clear search"
                title="Clear search"
              >
                <X size={13} strokeWidth={2} />
              </button>
            )}
            {normalizedQuery && searchMatches.length > 0 && (
              <div
                style={{
                  position: 'absolute',
                  top: 'calc(100% + 6px)',
                  left: 0,
                  width: '280px',
                  maxHeight: '240px',
                  overflowY: 'auto',
                  background: theme === 'dark' ? '#18181B' : '#FFFFFF',
                  border: '1px solid var(--border-subtle, #E5E0D8)',
                  borderRadius: '10px',
                  boxShadow: '0 10px 24px rgba(0,0,0,0.14)',
                  zIndex: 40,
                  padding: '4px',
                }}
              >
                {searchMatches.slice(0, 8).map((match) => (
                  <button
                    key={match.id}
                    type="button"
                    onClick={() => {
                      focusNodeOnCanvas(match);
                      setSearchQuery('');
                    }}
                    style={{
                      width: '100%',
                      textAlign: 'left',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: '8px',
                      padding: '6px 8px',
                      borderRadius: '6px',
                      border: 'none',
                      background: 'transparent',
                      color: 'inherit',
                      cursor: 'pointer',
                      fontSize: '12px',
                    }}
                  >
                    <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {match.data?.title}
                    </span>
                    <span className="rg-node-badge" data-node-type={match.data?.type}>
                      {match.data?.type}
                    </span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="rg-view-switch" role="group" aria-label="View Modes">
          {[
            { id: 'graph', label: 'Graph', Icon: GitBranch },
            { id: 'topic', label: 'Topic', Icon: Tag },
            { id: 'grid', label: 'Grid', Icon: List },
          ].map(({ id, label, Icon }) => (
            <button
              key={id}
              type="button"
              className={`rg-view-switch-btn ${viewMode === id ? 'is-active' : ''}`}
              onClick={() => setViewMode(id)}
            >
              <Icon size={13} strokeWidth={1.6} />
              <span>{label}</span>
            </button>
          ))}
        </div>

        <div className="rg-topbar-group">
          <div className="rg-topbar-dropdown">
            <button
              type="button"
              className="rg-btn rg-btn-secondary"
              onClick={() => setOpenTopMenu((prev) => (prev === 'actions' ? null : 'actions'))}
              aria-expanded={openTopMenu === 'actions'}
              title="Workspace AI quick actions"
            >
              <Sparkles size={14} strokeWidth={1.7} />
              <span>Actions</span>
              <ChevronDown size={13} strokeWidth={1.6} />
            </button>
            {openTopMenu === 'actions' && (
              <div className="rg-topbar-menu" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  disabled={isAnalyzing}
                  onClick={() => {
                    setOpenTopMenu(null);
                    runAnalyze();
                  }}
                >
                  <Sparkles size={15} strokeWidth={1.6} />
                  <span>{isAnalyzing ? 'Extracting...' : 'Extract Datasets & Notes'}</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    setModalMode('sandbox');
                  }}
                >
                  <Terminal size={15} strokeWidth={1.6} />
                  <span>Sandbox Experiment</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  disabled={isSuggesting}
                  onClick={() => {
                    setOpenTopMenu(null);
                    handleSuggestNext();
                  }}
                >
                  <Lightbulb size={15} strokeWidth={1.6} />
                  <span>{isSuggesting ? 'Thinking...' : 'Suggest Next Exp'}</span>
                </button>
              </div>
            )}
          </div>

          <button
            type="button"
            className="rg-btn rg-btn-secondary"
            disabled={!workspaceId}
            onClick={() => {
              setOpenTopMenu(null);
              if (selectedNode?.data?.type === 'code' || selectedNode?.data?.type === 'experiment') {
                openSandboxForNode(selectedNode.id, selectedNode.data?.paperNodeId || '', selectedNode.data?.title || '');
              } else if (selectedNode?.data?.type === 'paper') {
                openSandboxForNode('', selectedNode.id, selectedNode.data?.title || '');
              } else {
                const codeNode = nodes.find((nd) => nd.data?.type === 'code');
                if (codeNode) {
                  openSandboxForNode(codeNode.id, codeNode.data?.paperNodeId || '', codeNode.data?.title || '');
                } else {
                  openSandboxForNode('', '', '');
                }
              }
            }}
            title="Open persistent Python Research Sandbox IDE"
          >
            <Code2 size={14} strokeWidth={1.7} />
            <span>Sandbox IDE</span>
          </button>

          <div className="rg-topbar-dropdown">
            <button
              type="button"
              className="rg-btn rg-btn-ghost rg-btn-icon"
              onClick={() => setOpenTopMenu((prev) => (prev === 'more' ? null : 'more'))}
              aria-expanded={openTopMenu === 'more'}
              aria-label="Workspace actions and settings"
              title="More actions & settings"
            >
              <MoreHorizontal size={16} strokeWidth={1.7} />
            </button>
            {openTopMenu === 'more' && (
              <div className="rg-topbar-menu" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  disabled={nodes.length === 0 || isTidyingLayout}
                  onClick={() => {
                    setOpenTopMenu(null);
                    autoLayout();
                  }}
                >
                  <LayoutGrid size={15} strokeWidth={1.6} />
                  <span>Auto-Layout Graph</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    handleShareWorkspace(false);
                  }}
                >
                  <Share2 size={15} strokeWidth={1.6} />
                  <span>Share Snapshot</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    handleOpenTimeline();
                  }}
                >
                  <History size={15} strokeWidth={1.6} />
                  <span>Evolution Timeline</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    exportWorkspace();
                  }}
                >
                  <Download size={15} strokeWidth={1.6} />
                  <span>Export Markdown</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    setIsTeamModalOpen(true);
                  }}
                >
                  <Users size={15} strokeWidth={1.6} />
                  <span>Research Team ({agents.length})</span>
                </button>
                <div className="rg-topbar-menu-sep" />
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    setIsTeamModalOpen(true);
                  }}
                >
                  <Users size={15} strokeWidth={1.6} />
                  <span>Specialists ({agents.filter((a) => a.is_active).length})</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  onClick={() => {
                    setOpenTopMenu(null);
                    setModalMode('harness');
                  }}
                >
                  <Bot size={15} strokeWidth={1.6} />
                  <span>Advanced: Agent Prompt</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="rg-topbar-menu-item"
                  disabled={isResettingDemo}
                  onClick={() => {
                    setOpenTopMenu(null);
                    resetDemo();
                  }}
                >
                  <RotateCcw size={15} strokeWidth={1.6} />
                  <span>{isResettingDemo ? 'Resetting...' : 'Reset Workspace'}</span>
                </button>
              </div>
            )}
          </div>

          <div className="rg-mobile-switch" role="group" aria-label="Workspace Pane">
            <button
              type="button"
              className={`rg-view-switch-btn ${mobilePane === 'canvas' ? 'is-active' : ''}`}
              onClick={() => setMobilePane('canvas')}
            >
              <span>Canvas</span>
            </button>
            <button
              type="button"
              className={`rg-view-switch-btn ${mobilePane === 'chat' ? 'is-active' : ''}`}
              onClick={() => setMobilePane('chat')}
            >
              <span>Assistant</span>
            </button>
          </div>

          {(isOffline || offlineQueueCount > 0) && (
            <span className="rg-log-pill rg-log-pill-pending" style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
              <WifiOff size={11} /> {isOffline ? 'Offline' : 'Syncing'} ({offlineQueueCount})
            </span>
          )}

          <span className="rg-divider" aria-hidden="true" />
          <button
            type="button"
            className="rg-btn rg-btn-ghost"
            onClick={() => setIsEngineModalOpen(true)}
            title="Configure AI Engine"
            style={{ fontSize: '12px', color: 'var(--text-secondary)' }}
          >
            <span className="rg-engine-pill-dot" aria-hidden="true" />
            <span>{PROVIDERS[llmConfig.provider]?.shortLabel || 'Gemini'}</span>
          </button>
          <button
            type="button"
            className="rg-btn rg-btn-ghost rg-btn-icon"
            onClick={toggleTheme}
            aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
            title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
          >
            {theme === 'dark' ? (
              <Sun size={15} strokeWidth={1.6} />
            ) : (
              <Moon size={15} strokeWidth={1.6} />
            )}
          </button>
        </div>
      </header>

      {/* Main Content: Canvas + Agent Control Sidebar */}
      <div className="rg-main" data-mobile-pane={mobilePane}>
        {/* Interactive Canvas / Topic / Grid Views */}
        <div
          className={`rg-canvas-wrap ${isRightPanning ? 'is-right-panning' : ''}`}
          style={isRightPanning ? { cursor: 'grabbing' } : undefined}
          onMouseDownCapture={(e) => {
            if (
              viewMode !== 'grid' &&
              e.button === 2 &&
              !e.target.closest('.rg-floating-toolbar, .rg-inspector-card')
            ) {
              setIsRightPanning(true);
            }
          }}
          onContextMenu={(e) => {
            if (viewMode !== 'grid') {
              e.preventDefault();
            }
          }}
        >
          {viewMode === 'topic' && (
            <div
              style={{
                position: 'absolute',
                top: '12px',
                left: '12px',
                right: '12px',
                zIndex: 15,
                display: 'flex',
                flexWrap: 'wrap',
                gap: '6px',
                padding: '8px 12px',
                borderRadius: '10px',
                background: theme === 'dark' ? 'rgba(24,24,27,0.92)' : 'rgba(255,255,255,0.94)',
                border: '1px solid var(--border-subtle, #E5E0D8)',
                backdropFilter: 'blur(6px)',
              }}
            >
              <span style={{ fontSize: '12px', fontWeight: 600, alignSelf: 'center', marginRight: '4px' }}>
                Focused Topic:
              </span>
              <button
                type="button"
                className={`rg-suggestion-chip ${topicFilter === '' ? 'is-active' : ''}`}
                onClick={() => setTopicFilter('')}
              >
                All Nodes ({nodes.length})
              </button>
              {groupNodes.map((g) => (
                <button
                  key={g.id}
                  type="button"
                  className={`rg-suggestion-chip ${topicFilter === `group:${g.id}` ? 'is-active' : ''}`}
                  onClick={() => setTopicFilter(`group:${g.id}`)}
                >
                  Group: {g.data?.title}
                </button>
              ))}
              {allTags.map((tag) => (
                <button
                  key={tag}
                  type="button"
                  className={`rg-suggestion-chip ${topicFilter === `tag:${tag}` ? 'is-active' : ''}`}
                  onClick={() => setTopicFilter(`tag:${tag}`)}
                >
                  #{tag}
                </button>
              ))}
            </div>
          )}

          {viewMode === 'grid' ? (
            <div
              style={{
                height: '100%',
                overflowY: 'auto',
                padding: '24px',
                paddingLeft: selectedNode ? '332px' : '24px',
                transition: 'padding-left 160ms ease',
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))',
                gap: '16px',
                alignContent: 'start',
              }}
            >
              {displayedNodes
                .filter((n) => nodeMatchesSearch(n) && nodeMatchesTopic(n))
                .map((node) => {
                  const tags = Array.isArray(node.data?.tags) ? node.data.tags : [];
                  const visibleTags = tags.slice(0, 2);
                  const extraTags = tags.length - visibleTags.length;
                  const isSelected = selectedNode?.id === node.id;
                  return (
                    <div
                      key={node.id}
                      className="rg-card"
                      style={{
                        cursor: 'pointer',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '10px',
                        padding: '16px',
                        borderColor: isSelected ? 'var(--accent-primary)' : undefined,
                      }}
                      onClick={() => setSelectedNode(node)}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                        <span className="rg-node-badge" data-node-type={node.data?.type}>
                          {node.data?.type}
                        </span>
                        <button
                          type="button"
                          className="rg-btn rg-btn-ghost"
                          style={{ padding: '2px 7px', fontSize: '11px', height: '24px', color: 'var(--text-muted)' }}
                          onClick={(e) => {
                            e.stopPropagation();
                            focusNodeOnCanvas(node);
                          }}
                          title="Focus this node on the graph"
                        >
                          Graph ↗
                        </button>
                      </div>
                      <strong style={{ fontSize: '14px', lineHeight: 1.35 }}>{node.data?.title}</strong>
                      {node.data?.content && (
                        <p
                          style={{
                            fontSize: '12.5px',
                            color: 'var(--text-secondary)',
                            margin: 0,
                            lineHeight: 1.45,
                            display: '-webkit-box',
                            WebkitLineClamp: 3,
                            WebkitBoxOrient: 'vertical',
                            overflow: 'hidden',
                          }}
                        >
                          {String(node.data.content)}
                        </p>
                      )}
                      {(visibleTags.length > 0 || node.data?.groupTitle) && (
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '5px', marginTop: 'auto', paddingTop: '2px' }}>
                          {node.data?.groupTitle && (
                            <span className="rg-suggestion-chip">{node.data.groupTitle}</span>
                          )}
                          {visibleTags.map((t) => (
                            <span key={t} className="rg-suggestion-chip">
                              #{t}
                            </span>
                          ))}
                          {extraTags > 0 && (
                            <span className="rg-suggestion-chip">+{extraTags}</span>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
            </div>
          ) : (
            <ReactFlow
              colorMode={theme}
              nodeTypes={nodeTypes}
              nodes={displayedNodes}
              edges={displayedEdges}
              onInit={(inst) => {
                setRfInstance(inst);
                setZoomPercent(Math.round((inst.getZoom?.() || 1) * 100));
              }}
              onMove={(_, viewport) => {
                if (viewport?.zoom) {
                  setZoomPercent(Math.round(viewport.zoom * 100));
                }
              }}
              panOnDrag={canvasTool === 'pan' ? [0, 1, 2] : [1, 2]}
              selectionOnDrag={canvasTool === 'select'}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onNodeDoubleClick={(_, node) => {
                const nt = node?.data?.type;
                if (nt === 'code' || nt === 'experiment') {
                  openSandboxForNode(node.id, node.data?.paperNodeId || '', node.data?.title || '');
                }
              }}
              onNodesDelete={onNodesDelete}
              onEdgesDelete={onEdgesDelete}
              onDelete={handleElementsDelete}
              onNodeDragStart={onNodeDragStart}
              onNodeDragStop={onNodeDragStop}
              onConnect={onConnect}
              onNodeClick={(_, node) => setSelectedNode(node)}
              onPaneClick={() => setSelectedNode(null)}
              fitView
            >
              <Background
                variant={BackgroundVariant.Dots}
                color={theme === 'dark' ? '#27272A' : '#EAEAEA'}
                gap={24}
                size={1.25}
              />
              {displayedNodes.length > 50 && (
                <MiniMap
                  position="bottom-right"
                  pannable
                  zoomable
                  nodeColor={(node) => getNodeColor(node.data?.type, theme)}
                  maskColor={theme === 'dark' ? 'rgba(11, 11, 14, 0.72)' : 'rgba(250, 250, 250, 0.78)'}
                />
              )}
            </ReactFlow>
          )}

          {viewMode !== 'grid' && (
            <div className="rg-floating-toolbar">
              <div className="rg-floating-pill" role="group" aria-label="Canvas tool mode">
                <button
                  type="button"
                  className={`rg-tool-btn ${(isRightPanning ? 'pan' : canvasTool) === 'select' ? 'is-active' : ''}`}
                  onClick={() => setCanvasTool('select')}
                  title="Select / Box select"
                  aria-label="Pointer select tool"
                >
                  <MousePointer2 size={15} />
                </button>
                <button
                  type="button"
                  className={`rg-tool-btn ${(isRightPanning ? 'pan' : canvasTool) === 'pan' ? 'is-active' : ''}`}
                  onClick={() => setCanvasTool('pan')}
                  title="Hand / Pan canvas"
                  aria-label="Hand pan tool"
                >
                  <Hand size={15} />
                </button>
                <button
                  type="button"
                  className="rg-tool-btn"
                  disabled={nodes.length === 0 || isTidyingLayout}
                  onClick={autoLayout}
                  title="Auto-layout connected graph"
                  aria-label="Auto-layout graph"
                >
                  <LayoutGrid size={15} />
                </button>
              </div>
              <div className="rg-floating-pill" role="group" aria-label="Zoom controls">
                <button
                  type="button"
                  className="rg-tool-btn"
                  onClick={() => rfInstance?.zoomOut?.()}
                  title="Zoom out"
                  aria-label="Zoom out"
                >
                  <Minus size={14} />
                </button>
                <button
                  type="button"
                  className="rg-zoom-label"
                  onClick={() => rfInstance?.zoomTo?.(1, { duration: 200 })}
                  title="Reset zoom to 100%"
                >
                  {zoomPercent}%
                </button>
                <button
                  type="button"
                  className="rg-tool-btn"
                  onClick={() => rfInstance?.zoomIn?.()}
                  title="Zoom in"
                  aria-label="Zoom in"
                >
                  <Plus size={14} />
                </button>
              </div>
            </div>
          )}

          {/* Live Stitch-Style AI Cursors Overlay */}
          {Object.entries(liveCursors).map(([agentId, cur]) => (
            <div
              key={agentId}
              style={{
                position: 'absolute',
                left: 0,
                top: 0,
                transform: `translate(${Math.max(40, Math.min(720, cur.x))}px, ${Math.max(40, Math.min(480, cur.y))}px)`,
                transition: 'transform 380ms cubic-bezier(0.22, 1, 0.36, 1)',
                pointerEvents: 'none',
                zIndex: 25,
                display: 'flex',
                alignItems: 'flex-start',
                gap: '6px',
              }}
            >
              <MousePointer2 size={18} fill="#4F46E5" color="#FFFFFF" />
              <div
                style={{
                  background: '#4F46E5',
                  color: '#FFFFFF',
                  padding: '4px 10px',
                  borderRadius: '999px',
                  fontSize: '11.5px',
                  fontWeight: 500,
                  boxShadow: '0 6px 16px rgba(79, 70, 229, 0.28)',
                  whiteSpace: 'nowrap',
                }}
              >
                {cur.agent_name} · {cur.label}
              </div>
            </div>
          ))}

          {/* Share Snapshot Copy Floating Card */}
          {isShareOpen && (
            <div
              className="rg-card"
              style={{
                position: 'absolute',
                right: '16px',
                top: '16px',
                width: '360px',
                zIndex: 26,
                boxShadow: '0 12px 32px rgba(0,0,0,0.18)',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
                <strong style={{ fontSize: '13.5px' }}>Share Research Copy</strong>
                <button type="button" className="rg-inspector-close" onClick={() => setIsShareOpen(false)}>
                  <X size={13} />
                </button>
              </div>
              <p style={{ fontSize: '12px', opacity: 0.78, margin: '0 0 10px', lineHeight: 1.45 }}>
                Anyone with this link can view a read-only snapshot of your graph and agent history, then click <strong>Continue</strong> to copy it into their own account. Your workspace stays private to you.
              </p>
              {shareMeta && (
                <div style={{ fontSize: '11.5px', opacity: 0.72, marginBottom: '8px' }}>
                  Snapshot: {shareMeta.nodeCount} nodes · {shareMeta.logCount} history items
                </div>
              )}
              <div style={{ display: 'flex', gap: '6px', marginBottom: '10px' }}>
                <input
                  type="text"
                  readOnly
                  className="rg-input"
                  style={{ padding: '5px 8px', fontSize: '11.5px' }}
                  value={shareUrl}
                />
                <button
                  type="button"
                  className="rg-btn rg-btn-accent"
                  style={{ padding: '5px 10px', fontSize: '11.5px', whiteSpace: 'nowrap' }}
                  onClick={() => {
                    navigator.clipboard?.writeText(shareUrl);
                    setToast({ message: 'Share link copied!', type: 'success' });
                  }}
                >
                  Copy
                </button>
              </div>
              <button
                type="button"
                className="rg-btn rg-btn-secondary"
                style={{ width: '100%', justifyContent: 'center', fontSize: '12px' }}
                disabled={isRefreshingShare}
                onClick={() => handleShareWorkspace(true)}
              >
                {isRefreshingShare ? 'Creating Snapshot...' : 'Create New Snapshot Link'}
              </button>
            </div>
          )}

          {/* Suggest Next Best Experiment Floating Card */}
          {nextSuggestions && (
            <div
              className="rg-card"
              style={{
                position: 'absolute',
                right: '16px',
                top: '16px',
                width: '320px',
                zIndex: 24,
                boxShadow: '0 12px 32px rgba(0,0,0,0.16)',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
                <strong style={{ fontSize: '13px' }}>
                  Next Best Experiments ({nextSuggestions.memory_count || 0} memory rows)
                </strong>
                <button type="button" className="rg-inspector-close" onClick={() => setNextSuggestions(null)}>
                  <X size={13} />
                </button>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                {(nextSuggestions.suggestions || []).map((s, idx) => (
                  <div key={idx} style={{ padding: '8px', borderRadius: '8px', background: 'rgba(127,127,127,0.08)' }}>
                    <div style={{ fontSize: '12.5px', fontWeight: 600 }}>{s.title}</div>
                    <div style={{ fontSize: '11.5px', opacity: 0.78, margin: '3px 0 6px' }}>{s.why}</div>
                    <button
                      type="button"
                      className="rg-btn rg-btn-accent"
                      style={{ padding: '3px 8px', fontSize: '11px' }}
                      onClick={() => {
                        setNextSuggestions(null);
                        setModalMode('sandbox');
                      }}
                    >
                      Run in Sandbox
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Replayable Evolution Timeline Scrubber */}
          {timelineData && (
            <div
              className="rg-card"
              style={{
                position: 'absolute',
                left: '50%',
                bottom: '18px',
                transform: 'translateX(-50%)',
                width: '440px',
                maxWidth: 'calc(100% - 220px)',
                zIndex: 24,
                boxShadow: '0 12px 32px rgba(0,0,0,0.16)',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                <button
                  type="button"
                  className="rg-btn rg-btn-accent"
                  style={{ padding: '5px 9px' }}
                  onClick={() => {
                    if (timelineStep >= (timelineData.nodes?.length || 0)) setTimelineStep(0);
                    setIsPlayingTimeline((p) => !p);
                  }}
                >
                  {isPlayingTimeline ? <Pause size={13} /> : <Play size={13} />}
                </button>
                <input
                  type="range"
                  min={0}
                  max={timelineData.nodes?.length || 0}
                  value={timelineStep}
                  onChange={(e) => {
                    setIsPlayingTimeline(false);
                    setTimelineStep(Number(e.target.value));
                  }}
                  style={{ flex: 1 }}
                />
                <span style={{ fontSize: '12px', fontWeight: 600 }}>
                  {timelineStep}/{timelineData.nodes?.length || 0} nodes
                </span>
                <button type="button" className="rg-inspector-close" onClick={() => setTimelineData(null)}>
                  <X size={13} />
                </button>
              </div>
              {timelineStep > 0 && timelineData.nodes?.[timelineStep - 1] && (
                <div style={{ fontSize: '11.5px', opacity: 0.8, marginTop: '6px' }}>
                  Step {timelineStep}: [{timelineData.nodes[timelineStep - 1].type.toUpperCase()}]{' '}
                  {timelineData.nodes[timelineStep - 1].title}
                </div>
              )}
            </div>
          )}

          {/* Click-to-Inspect Detail Card */}
          {selectedNode && inspectorStyle && inspectorDetails && (
            <div
              className="rg-inspector-card"
              role="region"
              aria-label="Node Inspector"
              style={{
                borderLeft: `3px solid ${
                  inspectorType === 'note' ? 'var(--node-note-accent)' : inspectorStyle.accent
                }`,
              }}
            >
              <div className="rg-inspector-header">
                <span className="rg-node-badge" data-node-type={inspectorType}>
                  {inspectorType}
                </span>
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                  <button
                    type="button"
                    className="rg-btn rg-btn-ghost rg-btn-xs"
                    onClick={() => setIsEditingNode((v) => !v)}
                    style={{ fontSize: '11px', padding: '2px 7px' }}
                  >
                    <span>{isEditingNode ? 'Cancel' : 'Edit'}</span>
                  </button>
                  <button
                    type="button"
                    className="rg-inspector-close"
                    onClick={() => setSelectedNode(null)}
                    aria-label="Close detail card"
                    title="Close"
                  >
                    <X size={14} strokeWidth={2} />
                  </button>
                </div>
              </div>

              <h3 className="rg-inspector-title">{selectedNode.data?.title}</h3>

              {(inspectorType === 'paper' || inspectorType === 'code' || inspectorType === 'experiment') && (
                <div style={{ display: 'flex', gap: '6px', marginBottom: '10px' }}>
                  <button
                    type="button"
                    className="rg-btn rg-btn-accent"
                    style={{ flex: 1, justifyContent: 'center' }}
                    onClick={() => {
                      if (inspectorType === 'paper') {
                        openSandboxForNode('', selectedNode.id, selectedNode.data?.title || '');
                      } else {
                        openSandboxForNode(
                          selectedNode.id,
                          selectedNode.data?.paperNodeId || '',
                          selectedNode.data?.title || ''
                        );
                      }
                    }}
                  >
                    <Code2 size={14} strokeWidth={1.75} />
                    <span>Open VS Code Sandbox</span>
                  </button>
                </div>
              )}

              {isEditingNode && (
                <form
                  onSubmit={handleSaveInspectorEdits}
                  style={{
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '6px',
                    marginBottom: '12px',
                    padding: '10px',
                    borderRadius: '8px',
                    background: 'rgba(127,127,127,0.08)',
                  }}
                >
                  <input
                    type="text"
                    className="rg-input"
                    style={{ fontSize: '12px', padding: '5px 8px' }}
                    value={editTitle}
                    onChange={(e) => setEditTitle(e.target.value)}
                    placeholder="Node title"
                  />
                  <input
                    type="text"
                    className="rg-input"
                    style={{ fontSize: '11.5px', padding: '5px 8px' }}
                    value={editUrl}
                    onChange={(e) => setEditUrl(e.target.value)}
                    placeholder="URL (optional)"
                  />
                  <textarea
                    className="rg-textarea"
                    rows={4}
                    style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}
                    value={editContent}
                    onChange={(e) => setEditContent(e.target.value)}
                    placeholder="Code, notes, or execution output..."
                  />
                  <textarea
                    className="rg-textarea"
                    rows={2}
                    style={{ fontSize: '11px', fontFamily: 'var(--font-mono)' }}
                    value={editMetadata}
                    onChange={(e) => setEditMetadata(e.target.value)}
                    placeholder='Parameters / Metadata JSON (e.g. {"k": 5})'
                  />
                  <button
                    type="submit"
                    className="rg-btn rg-btn-accent"
                    disabled={isSavingNode}
                    style={{ justifyContent: 'center' }}
                  >
                    <span>{isSavingNode ? 'Saving...' : 'Save Node Changes'}</span>
                  </button>
                </form>
              )}

              {selectedNode.data?.url && (
                <a
                  href={selectedNode.data.url}
                  target="_blank"
                  rel="noreferrer"
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: '4px',
                    fontSize: '12px',
                    marginBottom: '8px',
                    color: 'var(--accent, #2563eb)',
                    wordBreak: 'break-all',
                  }}
                >
                  <ExternalLink size={12} />
                  <span>{selectedNode.data.url}</span>
                </a>
              )}

              <div className="rg-inspector-body">
                {inspectorDetails.prose && (
                  inspectorType === 'code' || inspectorType === 'experiment' ? (
                    <pre className="rg-inspector-code">{inspectorDetails.prose}</pre>
                  ) : (
                    <p className="rg-inspector-prose">{inspectorDetails.prose}</p>
                  )
                )}

                {inspectorDetails.metrics && (() => {
                  const internalKeys = new Set([
                    'inputs_from',
                    'sandbox_node_id',
                    'paper_node_id',
                    'source',
                    'files',
                    'ref',
                    'checks',
                  ]);
                  const cleanEntries = Object.entries(inspectorDetails.metrics).filter(
                    ([k]) => !internalKeys.has(k)
                  );
                  if (cleanEntries.length === 0) return null;
                  return (
                    <div
                      className="rg-metric-grid"
                      style={inspectorDetails.prose ? { marginTop: '10px' } : undefined}
                    >
                      {cleanEntries.map(([key, val]) => (
                        <div key={key} className="rg-metric-pill">
                          <span className="rg-metric-key">{key}</span>
                          <span className="rg-metric-val">
                            {typeof val === 'object' ? JSON.stringify(val) : String(val)}
                          </span>
                        </div>
                      ))}
                    </div>
                  );
                })()}

                {!inspectorDetails.prose && !inspectorDetails.metrics && (
                  <p className="rg-inspector-empty">No content or metrics recorded.</p>
                )}

                {(() => {
                  const tagCount = (selectedNode.data?.tags || []).length;
                  const commentCount = inspectorDetails.comments?.length || 0;
                  const hasGroup = Boolean(selectedNode.data?.groupId);
                  const metaCount = tagCount + commentCount + (hasGroup ? 1 : 0);
                  return (
                    <div style={{ marginTop: '10px', paddingTop: '8px', borderTop: '1px solid var(--border-paper)' }}>
                      <button
                        type="button"
                        onClick={() => setShowInspectorOrganize((v) => !v)}
                        aria-expanded={showInspectorOrganize}
                        style={{
                          width: '100%',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          background: 'transparent',
                          border: 'none',
                          padding: '2px 0',
                          cursor: 'pointer',
                          fontSize: '11.5px',
                          fontWeight: 500,
                          color: 'var(--text-muted)',
                        }}
                      >
                        <span>
                          {inspectorType !== 'group' ? 'Topic, Tags & Notes' : 'Tags & Notes'}
                          {metaCount > 0 ? ` (${metaCount})` : ''}
                        </span>
                        {showInspectorOrganize ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                      </button>

                      {showInspectorOrganize && (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', marginTop: '8px' }}>
                          {inspectorType !== 'group' && (
                            <div>
                              <label style={{ display: 'block', fontSize: '11px', fontWeight: 600, marginBottom: '4px', opacity: 0.75 }}>
                                Topic Group
                              </label>
                              <select
                                className="rg-input"
                                style={{ padding: '5px 8px', fontSize: '12px' }}
                                value={selectedNode.data?.groupId || ''}
                                onChange={(e) => handleGroupChange(e.target.value)}
                              >
                                <option value="">Ungrouped</option>
                                {groupNodes.map((g) => (
                                  <option key={g.id} value={g.id}>
                                    {g.data?.title}
                                  </option>
                                ))}
                              </select>
                            </div>
                          )}

                          <div>
                            <div style={{ fontSize: '11px', fontWeight: 600, marginBottom: '6px', opacity: 0.75 }}>
                              Tags
                            </div>
                            {tagCount > 0 && (
                              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px', marginBottom: '6px' }}>
                                {(selectedNode.data?.tags || []).map((tag) => (
                                  <span
                                    key={tag}
                                    className="rg-suggestion-chip"
                                    style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                                  >
                                    #{tag}
                                    <button
                                      type="button"
                                      onClick={() => handleRemoveTag(tag)}
                                      style={{ border: 'none', background: 'transparent', cursor: 'pointer', padding: 0, color: 'inherit' }}
                                      aria-label={`Remove tag ${tag}`}
                                    >
                                      <X size={10} />
                                    </button>
                                  </span>
                                ))}
                              </div>
                            )}
                            <form onSubmit={handleAddTag} style={{ display: 'flex', gap: '6px' }}>
                              <input
                                type="text"
                                className="rg-input"
                                style={{ padding: '4px 8px', fontSize: '12px' }}
                                value={newTagInput}
                                onChange={(e) => setNewTagInput(e.target.value)}
                                placeholder="Add tag..."
                              />
                              <button type="submit" className="rg-btn rg-btn-secondary" style={{ padding: '4px 8px' }}>
                                <Plus size={12} />
                              </button>
                            </form>
                          </div>

                          <div>
                            <div style={{ display: 'flex', alignItems: 'center', gap: '4px', fontSize: '11px', fontWeight: 600, marginBottom: '6px', opacity: 0.75 }}>
                              <MessageSquare size={12} />
                              <span>Comments & Highlights ({commentCount})</span>
                            </div>
                            {commentCount > 0 && (
                              <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', marginBottom: '8px', maxHeight: '120px', overflowY: 'auto' }}>
                                {inspectorDetails.comments.map((c) => (
                                  <div
                                    key={c.id}
                                    style={{
                                      fontSize: '12px',
                                      padding: '6px 8px',
                                      borderRadius: '6px',
                                      background: 'rgba(127,127,127,0.1)',
                                    }}
                                  >
                                    <div>{c.text}</div>
                                    {c.createdAt && (
                                      <div style={{ fontSize: '10px', opacity: 0.6, marginTop: '2px' }}>{c.createdAt}</div>
                                    )}
                                  </div>
                                ))}
                              </div>
                            )}
                            <form onSubmit={handleAddComment} style={{ display: 'flex', gap: '6px' }}>
                              <input
                                type="text"
                                className="rg-input"
                                style={{ padding: '4px 8px', fontSize: '12px' }}
                                value={newCommentInput}
                                onChange={(e) => setNewCommentInput(e.target.value)}
                                placeholder="Add comment or highlight..."
                              />
                              <button type="submit" className="rg-btn rg-btn-secondary" style={{ padding: '4px 8px' }}>
                                <Plus size={12} />
                              </button>
                            </form>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })()}
              </div>
            </div>
          )}
        </div>

        {/* Right-Hand Resizable Conversational Assistant Sidebar */}
        <aside
          className="rg-sidebar"
          style={{ width: `${sidebarWidth}px` }}
          aria-label="Research Assistant Chat"
        >
          <div
            className={`rg-sidebar-resizer ${isResizingSidebar ? 'is-dragging' : ''}`}
            onMouseDown={startSidebarResize}
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize assistant panel"
            title="Drag to resize panel"
          />

          <div
            className="rg-sidebar-tabs-header"
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: '8px',
            }}
          >
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
              <Sparkles size={15} strokeWidth={1.8} style={{ color: 'var(--accent-primary)' }} aria-hidden="true" />
              <span style={{ fontSize: '14px', fontWeight: 600, color: 'var(--text-ink)' }}>
                Research Assistant
              </span>
            </div>
            {pendingCount > 1 ? (
              <button
                type="button"
                className="rg-btn rg-btn-primary rg-btn-xs"
                onClick={handleApproveAll}
                disabled={pendingLogId !== null}
                title="Approve and apply all proposed graph changes"
              >
                {pendingLogId === 'all' ? 'Applying...' : `Approve All (${pendingCount})`}
              </button>
            ) : hasPendingApproval ? (
              <span className="rg-log-pill rg-log-pill-pending">
                Review Needed
              </span>
            ) : (
              <span style={{ fontSize: '11px', fontWeight: 500, color: 'var(--text-muted)' }}>
                Ready
              </span>
            )}
          </div>

          <div className="rg-sidebar-scroll" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            {(() => {
              const filteredLogs = [...logs]
                .reverse()
                .filter((log) => {
                  const act = log.action || '';
                  if (
                    act.startsWith('[CONTROLLER ROUTED]') ||
                    act.startsWith('[CONTROLLER SPAWNED]') ||
                    act.startsWith('[INTERNET:') ||
                    act.startsWith('[TOOL:') ||
                    act.startsWith('[CONTINUED COPY]')
                  ) {
                    return false;
                  }
                  return true;
                });

              if (filteredLogs.length === 0) {
                return (
                  <div className="rg-empty-state" style={{ marginTop: '20px', lineHeight: 1.55, fontSize: '13px' }}>
                    Paste a paper URL or ask me to find related literature, link datasets and code repositories, or build a reproducible sandbox.
                  </div>
                );
              }

              const RUN_START_PREFIXES = [
                'Run SMOTE',
                'Analyzed ',
                'What-If',
                '[SANDBOX',
                '[VERIFY',
                '[RUN EXPERIMENT]',
                'Reproduced ',
              ];
              const RUN_END_PREFIXES = [
                'Analyzed ',
                'Reproduction complete',
                'Reproduction failed',
                'What-If',
              ];
              const startsStandaloneRun = (action = '') =>
                RUN_START_PREFIXES.some((prefix) => action.startsWith(prefix));
              const endsStandaloneRun = (action = '') =>
                RUN_END_PREFIXES.some((prefix) => action.startsWith(prefix));
              const parseLogTime = (ts) => {
                if (!ts) return NaN;
                return Date.parse(ts);
              };

              const chatBlocks = [];
              let lastTurnOrigin = 'run';
              filteredLogs.forEach((log) => {
                if (log.action === '[USER CHAT]') {
                  lastTurnOrigin = 'chat';
                  const prev = chatBlocks[chatBlocks.length - 1];
                  const normalizedPrompt = String(log.reasoning || '').trim();
                  if (
                    prev?.kind === 'user' &&
                    normalizedPrompt &&
                    String(prev.log?.reasoning || '').trim() === normalizedPrompt
                  ) {
                    prev.log = log;
                  } else {
                    chatBlocks.push({ kind: 'user', id: `u-${log.id}`, log });
                  }
                } else if (log.action === '[AI CHAT]') {
                  lastTurnOrigin = 'chat';
                  chatBlocks.push({ kind: 'ai', id: `a-${log.id}`, log });
                } else {
                  const prev = chatBlocks[chatBlocks.length - 1];
                  const prevLastLog = prev?.kind === 'actions' ? prev.items[prev.items.length - 1] : null;
                  const prevTime = parseLogTime(prevLastLog?.created_at);
                  const currTime = parseLogTime(log.created_at);
                  const gapThreshold = prev?.fromChat ? 120000 : 30000;
                  const hasTimeGap =
                    Number.isFinite(prevTime) && Number.isFinite(currTime) && currTime - prevTime > gapThreshold;
                  const isNewRunBoundary =
                    !prev ||
                    prev.kind !== 'actions' ||
                    hasTimeGap ||
                    startsStandaloneRun(log.action) ||
                    (!prev.fromChat && endsStandaloneRun(prevLastLog?.action));

                  if (!isNewRunBoundary) {
                    prev.items.push(log);
                  } else {
                    const isFollowingUserChat = prev?.kind === 'user';
                    const fromChat =
                      (isFollowingUserChat && !startsStandaloneRun(log.action)) ||
                      (lastTurnOrigin === 'chat' &&
                        Boolean(prev?.fromChat) &&
                        !startsStandaloneRun(log.action) &&
                        !hasTimeGap);
                    if (!fromChat) {
                      lastTurnOrigin = 'run';
                    }
                    chatBlocks.push({
                      kind: 'actions',
                      id: `act-${log.id}`,
                      items: [log],
                      fromChat,
                    });
                  }
                }
              });

              return chatBlocks.map((block) => {
                if (block.kind === 'user') {
                  return (
                    <div
                      key={block.id}
                      style={{
                        alignSelf: 'flex-end',
                        maxWidth: '88%',
                        padding: '10px 14px',
                        borderRadius: '12px 12px 3px 12px',
                        backgroundColor: 'var(--accent-primary)',
                        color: 'var(--accent-primary-text)',
                        fontSize: '14px',
                        fontWeight: 400,
                        lineHeight: 1.5,
                        wordBreak: 'break-word',
                      }}
                    >
                      {block.log.reasoning}
                    </div>
                  );
                }

                if (block.kind === 'ai') {
                  const agentLabel = block.log.agent_name || 'Research Assistant';
                  const matchedAgent = agents.find((a) => a.name === block.log.agent_name);
                  const vote = ratedLogs[block.id];
                  return (
                    <div key={block.id} style={{ display: 'flex', flexDirection: 'column', gap: '4px', alignSelf: 'stretch' }}>
                      <div
                        style={{
                          alignSelf: 'flex-start',
                          maxWidth: '96%',
                          padding: '2px 2px',
                          color: 'var(--text-ink)',
                          fontSize: '14px',
                          fontWeight: 400,
                          lineHeight: 1.58,
                          wordBreak: 'break-word',
                        }}
                      >
                        {block.log.reasoning}
                      </div>
                      <div className="rg-chat-feedback-row">
                        <span>{agentLabel}</span>
                        {matchedAgent && (
                          <span className="rg-chat-feedback-actions">
                            <button
                              type="button"
                              className={`rg-chat-feedback-btn ${vote === 'up' ? 'is-chosen' : ''}`}
                              onClick={() => {
                                setRatedLogs((prev) => ({ ...prev, [block.id]: 'up' }));
                                handleRateAgent(matchedAgent.id, 0.2);
                              }}
                              title="Helpful response"
                              aria-label="Mark helpful"
                            >
                              <ThumbsUp size={11} strokeWidth={1.8} />
                            </button>
                            <button
                              type="button"
                              className={`rg-chat-feedback-btn ${vote === 'down' ? 'is-chosen' : ''}`}
                              onClick={() => {
                                setRatedLogs((prev) => ({ ...prev, [block.id]: 'down' }));
                                handleRateAgent(matchedAgent.id, -0.2);
                              }}
                              title="Needs improvement"
                              aria-label="Mark needs improvement"
                            >
                              <ThumbsDown size={11} strokeWidth={1.8} />
                            </button>
                          </span>
                        )}
                      </div>
                    </div>
                  );
                }

                const actionItems = block.items;
                const pendingItems = actionItems.filter((item) => item.approval_status === 'pending');
                const hasPendingInGroup = pendingItems.length > 0;
                const isExpanded =
                  expandedActionGroups[block.id] !== undefined
                    ? expandedActionGroups[block.id]
                    : hasPendingInGroup && actionItems.length <= 4;
                const standaloneHeadline = !block.fromChat
                  ? actionItems.find((item) =>
                      ['Analyzed ', 'Reproduction complete', 'Reproduction failed', 'What-If'].some((p) =>
                        String(item.action || '').startsWith(p)
                      )
                    )?.action || summarizeActionGroup(actionItems)
                  : summarizeActionGroup(actionItems);
                const naturalText = standaloneHeadline;
                const statusText = hasPendingInGroup
                  ? `${pendingItems.length} proposed change${pendingItems.length > 1 ? 's' : ''} awaiting review`
                  : `${actionItems.length} graph action${actionItems.length > 1 ? 's' : ''} applied`;
                const actionAgentName = actionItems[actionItems.length - 1]?.agent_name;
                const matchedActionAgent = actionAgentName
                  ? agents.find((a) => a.name === actionAgentName)
                  : null;
                const actionVote = ratedLogs[block.id];
                const runTimestamp = (() => {
                  const raw = actionItems[0]?.created_at;
                  if (!raw) return '';
                  const parsed = new Date(raw);
                  if (Number.isNaN(parsed.getTime())) return '';
                  return parsed.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
                })();

                return (
                  <div
                    key={block.id}
                    className="rg-action-block"
                    data-standalone-run={block.fromChat ? 'false' : 'true'}
                    style={{
                      display: 'flex',
                      flexDirection: 'column',
                      gap: '8px',
                      alignSelf: 'stretch',
                      ...(block.fromChat
                        ? {}
                        : {
                            paddingTop: '10px',
                            borderTop: '1px dashed var(--border-paper)',
                          }),
                    }}
                  >
                    {!block.fromChat && (
                      <div
                        className="rg-standalone-run-header"
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: '8px',
                        }}
                      >
                        <span
                          className="font-mono"
                          style={{
                            fontSize: '10px',
                            fontWeight: 600,
                            letterSpacing: '0.04em',
                            textTransform: 'uppercase',
                            color: 'var(--accent)',
                            background: 'var(--bg-subtle)',
                            border: '1px solid var(--border-paper)',
                            borderRadius: '999px',
                            padding: '2px 8px',
                          }}
                        >
                          Workspace Run
                        </span>
                        {runTimestamp && (
                          <span
                            className="font-mono"
                            style={{
                              fontSize: '10px',
                              color: 'var(--text-muted)',
                            }}
                          >
                            {runTimestamp}
                          </span>
                        )}
                      </div>
                    )}
                    <div
                      className="rg-action-summary"
                      style={{
                        fontSize: '14px',
                        fontWeight: 400,
                        lineHeight: 1.55,
                        color: 'var(--text-ink)',
                      }}
                    >
                      {naturalText}
                    </div>

                    {actionItems.length === 1 && !hasPendingInGroup ? (
                      <div
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: '8px',
                          fontSize: '11.5px',
                          color: 'var(--text-muted)',
                        }}
                      >
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
                          <CheckCircle2 size={12} strokeWidth={2} style={{ color: 'var(--status-idle)' }} />
                          <span>{actionAgentName || 'Applied'}</span>
                        </span>
                        {actionItems[0]?.node_id && (() => {
                          const targetNode = nodes.find((n) => n.id === actionItems[0].node_id);
                          return targetNode ? (
                            <button
                              type="button"
                              className="rg-btn rg-btn-ghost rg-btn-xs"
                              onClick={() => focusNodeOnCanvas(targetNode)}
                              style={{ padding: '1px 6px', fontSize: '11px' }}
                            >
                              <Eye size={11} />
                              <span>Focus</span>
                            </button>
                          ) : null;
                        })()}
                      </div>
                    ) : (
                      <>
                        <div className={`rg-action-summary ${hasPendingInGroup ? 'is-pending' : ''}`}>
                          <button
                            type="button"
                            className="rg-action-summary-header"
                            onClick={() =>
                              setExpandedActionGroups((prev) => ({
                                ...prev,
                                [block.id]: !isExpanded,
                              }))
                            }
                            aria-expanded={isExpanded}
                          >
                            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '7px', minWidth: 0 }}>
                              {hasPendingInGroup ? (
                                <span
                                  style={{
                                    width: '7px',
                                    height: '7px',
                                    borderRadius: '999px',
                                    backgroundColor: 'var(--accent-amber)',
                                    flexShrink: 0,
                                  }}
                                />
                              ) : (
                                <CheckCircle2
                                  size={14}
                                  strokeWidth={2}
                                  style={{ color: 'var(--status-idle)', flexShrink: 0 }}
                                />
                              )}
                              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                {statusText}
                              </span>
                            </div>
                            <span
                              style={{
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: '4px',
                                fontSize: '11px',
                                fontWeight: 500,
                                color: 'var(--text-muted)',
                                flexShrink: 0,
                              }}
                            >
                              <span>{isExpanded ? 'Hide' : 'Inspect'}</span>
                              {isExpanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                            </span>
                          </button>

                          {isExpanded && (
                            <div>
                              {actionItems.map((log) => {
                                const isPending = log.approval_status === 'pending';
                                const isDecisionBusy = pendingLogId !== null;
                                const isThisLogPending = pendingLogId === log.id;
                                const matchedNode = log.node_id
                                  ? nodes.find((n) => n.id === log.node_id)
                                  : null;

                                return (
                                  <div key={log.id} className="rg-action-item-row" style={{ flexDirection: 'column', gap: '6px' }}>
                                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px', width: '100%' }}>
                                      <div style={{ minWidth: 0 }}>
                                        <div style={{ fontSize: '12.5px', fontWeight: 500, color: 'var(--text-ink)', lineHeight: 1.4 }}>
                                          {formatFriendlyActionTitle(log)}
                                        </div>
                                        {log.reasoning && (
                                          <div style={{ marginTop: '2px', fontSize: '12px', color: 'var(--text-muted)', lineHeight: 1.45 }}>
                                            {log.reasoning}
                                          </div>
                                        )}
                                      </div>

                                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', flexShrink: 0 }}>
                                        {matchedNode && (
                                          <button
                                            type="button"
                                            className="rg-btn rg-btn-ghost rg-btn-xs"
                                            onClick={() => focusNodeOnCanvas(matchedNode)}
                                            title="Focus node on canvas"
                                          >
                                            <Eye size={12} />
                                            <span>Inspect</span>
                                          </button>
                                        )}
                                        {matchedNode && log.approval_status === 'approved' && (
                                          <button
                                            type="button"
                                            className="rg-btn rg-btn-ghost rg-btn-xs"
                                            style={{ color: 'var(--text-muted)' }}
                                            onClick={async () => {
                                              await onNodesDelete([matchedNode]);
                                              await refreshGraph(workspaceId);
                                            }}
                                            title="Undo by removing this node"
                                          >
                                            <RotateCcw size={11} />
                                            <span>Undo</span>
                                          </button>
                                        )}
                                      </div>
                                    </div>

                                    {isPending && (
                                      <>
                                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', width: '100%' }}>
                                          <button
                                            type="button"
                                            className="rg-btn rg-btn-primary rg-btn-xs"
                                            disabled={isDecisionBusy}
                                            onClick={() => handleDecision(log.id, 'approved')}
                                          >
                                            <Check size={12} strokeWidth={2} />
                                            <span>{isThisLogPending ? 'Applying...' : 'Approve'}</span>
                                          </button>
                                          <button
                                            type="button"
                                            className="rg-btn rg-btn-secondary rg-btn-xs"
                                            disabled={isDecisionBusy}
                                            onClick={() => handleDecision(log.id, 'rejected')}
                                          >
                                            <X size={12} strokeWidth={2} />
                                            <span>Dismiss</span>
                                          </button>
                                          <button
                                            type="button"
                                            className="rg-btn rg-btn-ghost rg-btn-xs"
                                            disabled={isDecisionBusy}
                                            onClick={() =>
                                              setRedirectLogId((prev) => (prev === log.id ? null : log.id))
                                            }
                                          >
                                            Revise
                                          </button>
                                        </div>
                                        {redirectLogId === log.id && (
                                          <form
                                            onSubmit={(e) => {
                                              e.preventDefault();
                                              if (!redirectFeedback.trim()) return;
                                              handleDecision(log.id, 'redirected', redirectFeedback);
                                            }}
                                            style={{ display: 'flex', gap: '6px', width: '100%' }}
                                          >
                                            <input
                                              type="text"
                                              className="rg-input"
                                              style={{ padding: '4px 8px', fontSize: '12px' }}
                                              value={redirectFeedback}
                                              onChange={(e) => setRedirectFeedback(e.target.value)}
                                              placeholder="Describe how to revise..."
                                            />
                                            <button type="submit" className="rg-btn rg-btn-primary rg-btn-xs">
                                              Send
                                            </button>
                                          </form>
                                        )}
                                      </>
                                    )}
                                  </div>
                                );
                              })}
                            </div>
                          )}
                        </div>

                        {actionAgentName && (
                          <div className="rg-chat-feedback-row">
                            <span>{actionAgentName}</span>
                            {matchedActionAgent && (
                              <span className="rg-chat-feedback-actions">
                                <button
                                  type="button"
                                  className={`rg-chat-feedback-btn ${actionVote === 'up' ? 'is-chosen' : ''}`}
                                  onClick={() => {
                                    setRatedLogs((prev) => ({ ...prev, [block.id]: 'up' }));
                                    handleRateAgent(matchedActionAgent.id, 0.2);
                                  }}
                                  title="Helpful actions"
                                  aria-label="Mark actions helpful"
                                >
                                  <ThumbsUp size={11} strokeWidth={1.8} />
                                </button>
                                <button
                                  type="button"
                                  className={`rg-chat-feedback-btn ${actionVote === 'down' ? 'is-chosen' : ''}`}
                                  onClick={() => {
                                    setRatedLogs((prev) => ({ ...prev, [block.id]: 'down' }));
                                    handleRateAgent(matchedActionAgent.id, -0.2);
                                  }}
                                  title="Actions need improvement"
                                  aria-label="Mark actions need improvement"
                                >
                                  <ThumbsDown size={11} strokeWidth={1.8} />
                                </button>
                              </span>
                            )}
                          </div>
                        )}
                      </>
                    )}
                  </div>
                );
              });
            })()}
          </div>

          {pendingLogsList.length > 0 && (
            <div className="rg-pending-tray" aria-label="Pending proposed node changes">
              <div className="rg-pending-tray-head">
                <button
                  type="button"
                  className="rg-pending-tray-toggle"
                  onClick={() => setIsPendingTrayExpanded((v) => !v)}
                >
                  <span className="rg-pending-tray-dot" aria-hidden="true" />
                  <span>
                    {pendingLogsList.length} pending change{pendingLogsList.length > 1 ? 's' : ''}
                  </span>
                  {isPendingTrayExpanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                </button>
                <div className="rg-pending-tray-bulk">
                  <button
                    type="button"
                    className="rg-node-reject-btn"
                    style={{ height: '24px', padding: '0 8px', fontSize: '11.5px', flex: 'none' }}
                    disabled={pendingLogId !== null}
                    onClick={handleRejectAll}
                  >
                    <X size={11} strokeWidth={2.2} />
                    <span>Reject All</span>
                  </button>
                  <button
                    type="button"
                    className="rg-node-approve-btn"
                    style={{ height: '24px', padding: '0 8px', fontSize: '11.5px', flex: 'none' }}
                    disabled={pendingLogId !== null}
                    onClick={handleApproveAll}
                  >
                    <Check size={11} strokeWidth={2.2} />
                    <span>{pendingLogId === 'all' ? 'Applying...' : 'Accept All'}</span>
                  </button>
                </div>
              </div>

              {isPendingTrayExpanded && (
                <div className="rg-pending-tray-list">
                  {pendingLogsList.map((log) => {
                    const payload = tryParseJsonObject(log.payload_json) || {};
                    const vTargetId =
                      payload.tool === 'create_node'
                        ? `pending_node_${log.id}`
                        : log.node_id || payload.args?.node_id || '';
                    const targetNode = vTargetId
                      ? displayedNodes.find((n) => n.id === vTargetId)
                      : null;
                    const busy = pendingLogId !== null;
                    return (
                      <div key={log.id} className="rg-pending-tray-item">
                        <button
                          type="button"
                          className="rg-pending-tray-label"
                          onClick={() => {
                            if (targetNode) focusNodeOnCanvas(targetNode);
                          }}
                          title={targetNode ? 'Focus proposed node on canvas' : formatFriendlyActionTitle(log)}
                        >
                          <span className="rg-pending-node-pill" style={{ padding: '1px 5px', fontSize: '10px' }}>
                            +
                          </span>
                          <span className="rg-pending-tray-title">{formatFriendlyActionTitle(log)}</span>
                        </button>
                        <div className="rg-pending-tray-btns">
                          <button
                            type="button"
                            className="rg-tray-icon-accept"
                            disabled={busy}
                            onClick={() => handleDecision(log.id, 'approved')}
                            title="Accept and add"
                            aria-label={`Accept ${formatFriendlyActionTitle(log)}`}
                          >
                            <Check size={12} strokeWidth={2.4} />
                          </button>
                          <button
                            type="button"
                            className="rg-tray-icon-reject"
                            disabled={busy}
                            onClick={() => handleDecision(log.id, 'rejected')}
                            title="Reject"
                            aria-label={`Reject ${formatFriendlyActionTitle(log)}`}
                          >
                            <X size={12} strokeWidth={2.4} />
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {isChatSending && (
            <div
              style={{
                padding: '7px 14px',
                borderTop: '1px solid var(--border-paper)',
                background: 'var(--bg-subtle)',
                fontSize: '12px',
                color: 'var(--accent-primary)',
                display: 'flex',
                alignItems: 'center',
                gap: '7px',
              }}
            >
              <Sparkles size={13} strokeWidth={1.9} />
              <span>Agent creating nodes, running sandbox code &amp; verifying results...</span>
            </div>
          )}

          <form
            onSubmit={handleSendChat}
            style={{
              padding: '12px 14px 14px',
              borderTop: '1px solid var(--border-paper)',
              background: 'var(--bg-surface)',
              display: 'flex',
              flexDirection: 'column',
              gap: '8px',
            }}
          >
            <textarea
              className="rg-textarea"
              rows={2}
              style={{ fontSize: '13.5px', padding: '9px 11px', resize: 'none', lineHeight: 1.45 }}
              value={chatInput}
              onChange={(e) => setChatInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  handleSendChat();
                }
              }}
              placeholder="Ask about a paper, find code/datasets, or modify the graph..."
              disabled={isChatSending || !workspaceId}
            />
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '12px', color: 'var(--text-muted)', cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={chatAutoApprove}
                  onChange={(e) => setChatAutoApprove(e.target.checked)}
                  disabled={isChatSending}
                />
                <span>Auto-apply changes</span>
              </label>
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                {supportsVoice && (
                  <button
                    type="button"
                    className={`rg-btn rg-btn-ghost rg-btn-icon ${isListening ? 'is-listening' : ''}`}
                    style={{
                      width: '30px',
                      height: '30px',
                      color: isListening ? 'var(--accent-primary)' : 'var(--text-muted)',
                    }}
                    onClick={toggleVoiceInput}
                    disabled={isChatSending || !workspaceId}
                    title={isListening ? 'Stop voice dictation' : 'Voice prompt'}
                    aria-label={isListening ? 'Stop voice dictation' : 'Voice prompt'}
                  >
                    {isListening ? <MicOff size={14} strokeWidth={1.8} /> : <Mic size={14} strokeWidth={1.8} />}
                  </button>
                )}
                {isChatSending ? (
                  <button
                    type="button"
                    className="rg-btn rg-btn-secondary rg-btn-xs"
                    style={{ height: '30px', padding: '0 12px', fontSize: '12.5px', gap: '5px' }}
                    onClick={handleStopChat}
                    title="Stop assistant response"
                  >
                    <Square size={10} fill="currentColor" strokeWidth={1.8} />
                    <span>Stop</span>
                  </button>
                ) : (
                  <button
                    type="submit"
                    className="rg-btn rg-btn-primary rg-btn-xs"
                    style={{ height: '30px', padding: '0 14px', fontSize: '12.5px' }}
                    disabled={!chatInput.trim() || !workspaceId}
                  >
                    Send
                  </button>
                )}
              </div>
            </div>
          </form>
        </aside>
      </div>

      {/* Custom Editorial Modal */}
      {modalMode && (
        <ActionModal
          key={modalMode}
          mode={modalMode}
          onClose={() => {
            if (!isModalSubmitting) setModalMode(null);
          }}
          onSubmit={handleModalSubmit}
          isSubmitting={isModalSubmitting}
        />
      )}

      {/* LLM Engine Configuration Modal */}
      {isEngineModalOpen && (
        <EngineModal
          onClose={() => setIsEngineModalOpen(false)}
          onSaved={(saved) => setLlmConfig(saved)}
        />
      )}

      {/* Clean Research Team Management Modal */}
      {isTeamModalOpen && (
        <div
          className="rg-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Research Team"
          onClick={(e) => {
            if (e.target === e.currentTarget) setIsTeamModalOpen(false);
          }}
        >
          <div className="rg-modal-card" style={{ maxWidth: '520px' }}>
            <div className="rg-modal-header">
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                <Users size={16} strokeWidth={1.7} style={{ color: 'var(--accent-primary)' }} />
                <span style={{ fontSize: '15px', fontWeight: 600, color: 'var(--text-ink)' }}>
                  Research Team
                </span>
              </div>
              <button
                type="button"
                className="rg-inspector-close"
                onClick={() => setIsTeamModalOpen(false)}
                aria-label="Close Research Team"
              >
                <X size={15} strokeWidth={2} />
              </button>
            </div>

            <p style={{ margin: '6px 0 14px', fontSize: '12.5px', color: 'var(--text-muted)', lineHeight: 1.45 }}>
              The controller automatically picks the best specialist for each prompt. Quietly pause or mute any specialist below.
            </p>

            <div className="rg-team-list">
              {agents.length === 0 ? (
                <div style={{ padding: '16px', fontSize: '12.5px', color: 'var(--text-muted)', textAlign: 'center' }}>
                  No specialists registered yet.
                </div>
              ) : (
                agents.map((agent) => {
                  const statusLabel = !agent.is_active
                    ? 'Muted'
                    : agent.status === 'paused'
                    ? 'Paused'
                    : agent.status === 'working'
                    ? 'Working'
                    : 'Active';
                  return (
                    <div key={agent.id} className="rg-team-row" style={{ opacity: agent.is_active ? 1 : 0.6 }}>
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontSize: '13px', fontWeight: 500, color: 'var(--text-ink)' }}>
                          {agent.name}
                        </div>
                        <div style={{ fontSize: '11.5px', color: 'var(--text-muted)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {agent.role}
                        </div>
                      </div>

                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', flexShrink: 0 }}>
                        <span className="rg-team-status">{statusLabel}</span>
                        {agent.is_active ? (
                          <>
                            <button
                              type="button"
                              className="rg-btn rg-btn-ghost rg-btn-xs"
                              onClick={() => handlePauseResumeAgent(agent)}
                            >
                              {agent.status === 'paused' ? 'Resume' : 'Pause'}
                            </button>
                            <button
                              type="button"
                              className="rg-btn rg-btn-ghost rg-btn-xs"
                              onClick={() => handleToggleAgentActive(agent)}
                            >
                              Mute
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            className="rg-btn rg-btn-secondary rg-btn-xs"
                            onClick={() => handleToggleAgentActive(agent)}
                          >
                            Restore
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })
              )}
            </div>

            <form
              onSubmit={handleSpawnAgent}
              style={{
                marginTop: '14px',
                paddingTop: '14px',
                borderTop: '1px solid var(--border-paper)',
                display: 'flex',
                gap: '8px',
                alignItems: 'center',
              }}
            >
              <input
                type="text"
                className="rg-input"
                style={{ flex: 1, fontSize: '12.5px', padding: '7px 10px' }}
                placeholder="Specialist name (e.g. Data Curator)"
                value={newAgentName}
                onChange={(e) => setNewAgentName(e.target.value)}
              />
              <input
                type="text"
                className="rg-input"
                style={{ flex: 1.2, fontSize: '12.5px', padding: '7px 10px' }}
                placeholder="Focus (e.g. Benchmark verifier)"
                value={newAgentRole}
                onChange={(e) => setNewAgentRole(e.target.value)}
              />
              <button
                type="submit"
                className="rg-btn rg-btn-primary rg-btn-xs"
                style={{ height: '32px', padding: '0 12px' }}
                disabled={!newAgentName.trim() || !newAgentRole.trim()}
              >
                + Add
              </button>
            </form>
          </div>
        </div>
      )}

      {/* Persistent Coding Sandbox IDE */}
      {isSandboxOpen && workspaceId && (
        <SandboxIDE
          workspaceId={workspaceId}
          paperNodes={paperNodes}
          initialPaperNodeId={sandboxPaperNodeId}
          sandboxNodeId={sandboxNodeId}
          sandboxNodeTitle={sandboxNodeTitle}
          onClose={() => {
            setIsSandboxOpen(false);
            setSandboxPaperNodeId('');
            setSandboxNodeId('');
            setSandboxNodeTitle('');
          }}
          onLogResult={handleLogSandboxResult}
          onSandboxNodeChange={(newId, newTitle) => {
            if (newId) setSandboxNodeId(newId);
            if (newTitle) setSandboxNodeTitle(newTitle);
          }}
          onGraphChanged={async () => {
            await refreshGraph(workspaceId);
            await fetchAgentData();
          }}
        />
      )}

      {/* Subtle Bottom-Center Toast */}
      {toast && (
        <div className="rg-toast-wrap" role="status" aria-live="polite">
          <div className={`rg-toast ${toast.type === 'success' ? 'is-success' : ''}`}>
            {toast.type === 'success' ? (
              <CheckCircle2 size={16} strokeWidth={2} className="rg-toast-icon" aria-hidden="true" />
            ) : (
              <AlertCircle size={16} strokeWidth={2} className="rg-toast-icon" aria-hidden="true" />
            )}
            <span className="rg-toast-msg">{toast.message}</span>
            <button
              type="button"
              className="rg-inspector-close"
              onClick={() => setToast(null)}
              aria-label="Dismiss notification"
            >
              <X size={13} strokeWidth={2} />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
