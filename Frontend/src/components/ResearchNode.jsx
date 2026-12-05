import { Handle, Position } from '@xyflow/react';
import {
  AlertTriangle,
  BookOpen,
  Check,
  CheckCircle2,
  Code2,
  Database,
  ExternalLink,
  FileText,
  FlaskConical,
  Folder,
  HelpCircle,
  MessageSquare,
  StickyNote,
  X,
} from 'lucide-react';
import { getNodeTypeStyle } from '../nodeStyles';

const NODE_ICONS = {
  paper: FileText,
  reference: BookOpen,
  question: HelpCircle,
  what_if: HelpCircle,
  dataset: Database,
  experiment: FlaskConical,
  code: Code2,
  result: CheckCircle2,
  error_fix: AlertTriangle,
  note: StickyNote,
  group: Folder,
};

function formatNodePreview(content, nodeType) {
  if (typeof content !== 'string') return null;
  const trimmed = content.trim();
  if (!trimmed) return null;

  if (trimmed.startsWith('{')) {
    try {
      const parsed = JSON.parse(trimmed);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        const lines = Object.entries(parsed)
          .slice(0, 3)
          .map(([k, v]) => `${k}: ${JSON.stringify(v)}`);
        return {
          text: lines.join('\n'),
          isCode: true,
        };
      }
    } catch {
      // Fall through to prose preview
    }
  }

  return {
    text: trimmed.replace(/\s+/g, ' ').slice(0, 140),
    isCode: nodeType === 'code' || nodeType === 'experiment',
  };
}

function getSafeDomain(url) {
  if (!url || typeof url !== 'string') return '';
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return '';
  }
}

export default function ResearchNode({ id, data, selected }) {
  const nodeType = data?.type || 'note';
  const isGroup = nodeType === 'group';
  const typeStyle = getNodeTypeStyle(nodeType);
  const TypeIcon = NODE_ICONS[nodeType] || StickyNote;
  const preview = formatNodePreview(data?.content, nodeType);
  const tags = Array.isArray(data?.tags) ? data.tags : [];
  const commentsCount = Number(data?.commentsCount || 0);
  const groupTitle = data?.groupTitle || '';
  const domain = getSafeDomain(data?.url);
  const dotColor = typeStyle?.accent || '#4F46E5';

  let parsedMeta = {};
  try {
    parsedMeta =
      typeof data?.metadata === 'string'
        ? JSON.parse(data.metadata || '{}')
        : data?.metadata || {};
  } catch {
    parsedMeta = {};
  }

  const exitCode = parsedMeta?.exit_code;
  const verdict = parsedMeta?.verdict;
  const isNodeVerified = verdict ? verdict === 'PASS' && exitCode === 0 : exitCode === 0;
  const verifiedTier = parsedMeta?.verified_tier;
  const verifiedReason = parsedMeta?.verified_reason || '';
  const tierBadgeLabel =
    verifiedTier === 'official'
      ? 'Official'
      : verifiedTier === 'top_reimplementation'
        ? 'Top Repo'
        : verifiedTier === 'relevant'
          ? 'Verified Ref'
          : '';
  const isPendingApproval = Boolean(data?.isPendingApproval);
  const isApprovalBusy = Boolean(data?.isApprovalBusy);
  const isVirtualPending = isPendingApproval && String(id || '').startsWith('pending_node_');
  const paramCount = parsedMeta?.parameters ? Object.keys(parsedMeta.parameters).length : 0;
  const hasFooter =
    tags.length > 0 ||
    groupTitle ||
    commentsCount > 0 ||
    domain ||
    paramCount > 0 ||
    exitCode !== undefined ||
    (!isVirtualPending && (nodeType === 'code' || nodeType === 'experiment' || nodeType === 'paper'));

  return (
    <div
      className={`rg-research-node ${selected ? 'is-selected' : ''} ${isPendingApproval ? 'is-pending-review' : ''}`}
      data-node-type={nodeType}
      style={
        isGroup
          ? {
              border: '1.5px dashed var(--accent-primary)',
              background: 'var(--status-working-bg)',
              minWidth: '290px',
            }
          : undefined
      }
    >
      <Handle type="target" position={Position.Top} className="rg-handle" />
      <Handle type="target" position={Position.Left} id="left" className="rg-handle" />

      <div className="rg-research-node-header">
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
          <span className="rg-node-badge" data-node-type={nodeType}>
            <TypeIcon size={12} strokeWidth={1.8} style={{ color: dotColor }} aria-hidden="true" />
            <span>{typeStyle?.label || nodeType}</span>
          </span>
          {isPendingApproval && (
            <span className="rg-pending-node-pill">Proposed</span>
          )}
          {isNodeVerified && !isPendingApproval && (
            <span
              className="rg-meta-chip"
              style={{
                color: 'var(--status-idle)',
                borderColor: 'var(--log-approved-border)',
                backgroundColor: 'var(--status-idle-bg)',
              }}
            >
              Verified
            </span>
          )}
          {!isNodeVerified && (typeof exitCode === 'number' || verdict === 'FAIL') && (
            <span
              className="rg-meta-chip"
              style={{
                color: 'var(--status-danger)',
                borderColor: 'var(--status-danger-border)',
                backgroundColor: 'var(--status-danger-bg)',
              }}
            >
              {verdict === 'FAIL' && exitCode === 0 ? 'Logic Fail' : `Exit ${exitCode}`}
            </span>
          )}
          {!isNodeVerified && !verdict && tierBadgeLabel && (
            <span
              className="rg-meta-chip"
              title={verifiedReason || 'Verified by Gatekeeper Verifier Agent'}
              style={{
                color: 'var(--status-idle)',
                borderColor: 'var(--log-approved-border)',
                backgroundColor: 'var(--status-idle-bg)',
              }}
            >
              {tierBadgeLabel}
            </span>
          )}
        </div>

        {!isPendingApproval && (
          <button
            type="button"
            className="rg-node-delete nodrag nopan"
            onClick={(e) => {
              e.stopPropagation();
              data?.onDelete?.(id);
            }}
            title="Delete node"
            aria-label={`Delete ${data?.title || 'node'}`}
          >
            <X size={13} strokeWidth={2} />
          </button>
        )}
      </div>

      <div className="rg-research-node-title" title={data?.title}>
        {data?.title}
      </div>

      {preview && (
        <div
          className={`rg-research-node-preview ${preview.isCode ? 'is-code-block' : ''}`}
          title={preview.text}
        >
          {preview.text}
        </div>
      )}

      {hasFooter && (
        <div className="rg-node-footer">
          <div className="rg-node-meta-row">
            {domain && <span className="rg-meta-chip">{domain}</span>}
            {paramCount > 0 && <span className="rg-meta-chip">{paramCount} params</span>}
            {groupTitle && (
              <span className="rg-meta-chip">
                <Folder size={10} />
                {groupTitle}
              </span>
            )}
            {!domain &&
              tags.slice(0, 2).map((tag) => (
                <span key={tag} className="rg-meta-chip">
                  {tag}
                </span>
              ))}
            {commentsCount > 0 && (
              <span className="rg-meta-chip">
                <MessageSquare size={10} />
                {commentsCount}
              </span>
            )}
          </div>

          <div style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', marginLeft: 'auto' }}>
            {!isVirtualPending && (nodeType === 'code' || nodeType === 'experiment') && data?.onOpenSandbox && (
              <button
                type="button"
                className="rg-node-action-btn nodrag nopan"
                onClick={(e) => {
                  e.stopPropagation();
                  data.onOpenSandbox(id, data?.paperNodeId || '');
                }}
                title="Open multi-file Sandbox IDE"
              >
                <Code2 size={11} strokeWidth={1.8} />
                <span>Open IDE</span>
              </button>
            )}
            {!isVirtualPending && nodeType === 'paper' && data?.onOpenSandbox && (
              <button
                type="button"
                className="rg-node-action-btn nodrag nopan"
                onClick={(e) => {
                  e.stopPropagation();
                  data.onOpenSandbox('', id);
                }}
                title="Reproduce this paper in Sandbox IDE"
              >
                <FlaskConical size={11} strokeWidth={1.8} />
                <span>Reproduce</span>
              </button>
            )}
            {data?.url && (
              <a
                href={data.url}
                target="_blank"
                rel="noopener noreferrer"
                className="rg-node-action-btn nodrag nopan"
                onClick={(e) => e.stopPropagation()}
                title={data.url}
              >
                <ExternalLink size={11} strokeWidth={1.8} />
              </a>
            )}
          </div>
        </div>
      )}

      {isPendingApproval && (
        <div className="rg-node-approval-bar nodrag nopan">
          <button
            type="button"
            className="rg-node-approve-btn"
            disabled={isApprovalBusy}
            onClick={(e) => {
              e.stopPropagation();
              data?.onApprovePending?.();
            }}
            title="Accept and add to workspace"
          >
            <Check size={12} strokeWidth={2.4} />
            <span>{isApprovalBusy ? 'Adding...' : 'Accept'}</span>
          </button>
          <button
            type="button"
            className="rg-node-reject-btn"
            disabled={isApprovalBusy}
            onClick={(e) => {
              e.stopPropagation();
              data?.onRejectPending?.();
            }}
            title="Reject proposed node"
          >
            <X size={12} strokeWidth={2.4} />
            <span>Reject</span>
          </button>
        </div>
      )}

      <Handle type="source" position={Position.Bottom} className="rg-handle" />
      <Handle type="source" position={Position.Right} id="right" className="rg-handle" />
    </div>
  );
}
