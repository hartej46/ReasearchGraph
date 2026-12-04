import React, { useMemo } from 'react';
import { diffLines } from 'diff';

function parseUnifiedPatch(patchText = '') {
  const lines = patchText.split('\n');
  const rows = [];
  for (const line of lines) {
    if (line.startsWith('--- ') || line.startsWith('+++ ')) continue;
    if (line.startsWith('@@')) {
      rows.push({ kind: 'hunk', sign: '@', text: line });
    } else if (line.startsWith('+')) {
      rows.push({ kind: 'add', sign: '+', text: line.slice(1) });
    } else if (line.startsWith('-')) {
      rows.push({ kind: 'del', sign: '-', text: line.slice(1) });
    } else {
      rows.push({ kind: 'ctx', sign: ' ', text: line.startsWith(' ') ? line.slice(1) : line });
    }
  }
  return rows;
}

export default function UnifiedDiffViewer({
  before = '',
  after = '',
  patchText = '',
  filename = '',
}) {
  const rows = useMemo(() => {
    if (patchText && patchText.trim()) {
      return parseUnifiedPatch(patchText);
    }
    const parts = diffLines(before || '', after || '');
    const out = [];
    for (const part of parts) {
      const lines = part.value.split('\n');
      if (lines.length > 0 && lines[lines.length - 1] === '') {
        lines.pop();
      }
      const kind = part.added ? 'add' : part.removed ? 'del' : 'ctx';
      const sign = part.added ? '+' : part.removed ? '-' : ' ';
      // Condense large unchanged blocks
      if (kind === 'ctx' && lines.length > 6) {
        lines.slice(0, 2).forEach((t) => out.push({ kind: 'ctx', sign: ' ', text: t }));
        out.push({ kind: 'hunk', sign: '…', text: `${lines.length - 4} unchanged line(s)` });
        lines.slice(-2).forEach((t) => out.push({ kind: 'ctx', sign: ' ', text: t }));
      } else {
        lines.forEach((t) => out.push({ kind, sign, text: t }));
      }
    }
    return out;
  }, [before, after, patchText]);

  return (
    <div className="rg-diff-viewer" role="region" aria-label={filename ? `Diff for ${filename}` : 'Code diff'}>
      {filename && <div className="rg-diff-header">{filename}</div>}
      <div className="rg-diff-lines">
        {rows.length === 0 ? (
          <div className="rg-diff-line is-ctx">
            <span className="rg-diff-sign"> </span>
            <span className="rg-diff-text">(No line differences)</span>
          </div>
        ) : (
          rows.map((r, idx) => (
            <div key={idx} className={`rg-diff-line is-${r.kind}`}>
              <span className="rg-diff-sign">{r.sign}</span>
              <span className="rg-diff-text">{r.text}</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
