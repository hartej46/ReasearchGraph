import { useId } from 'react';

export default function BrandMark({ size = 24, className = '' }) {
  const uid = useId().replace(/:/g, '');
  const gradEdge = `${uid}-edge`;
  const gradAccent = `${uid}-accent`;
  const gradHalo = `${uid}-halo`;

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 48 48"
      fill="none"
      aria-hidden="true"
      className={`rg-brand-mark ${className}`.trim()}
    >
      <defs>
        <linearGradient id={gradEdge} x1="8" y1="8" x2="40" y2="40" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#10B981" stopOpacity="0.88" />
          <stop offset="55%" stopColor="#0D9488" stopOpacity="0.72" />
          <stop offset="100%" stopColor="#475569" stopOpacity="0.65" />
        </linearGradient>
        <linearGradient id={gradAccent} x1="6" y1="6" x2="42" y2="42" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#10B981" />
          <stop offset="55%" stopColor="#0D9488" />
          <stop offset="100%" stopColor="#475569" />
        </linearGradient>
        <radialGradient id={gradHalo} cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="#10B981" stopOpacity="0.24" />
          <stop offset="100%" stopColor="#0D9488" stopOpacity="0.04" />
        </radialGradient>
      </defs>

      {/* Connecting Graph Edges (trimmed to node radii for transparent crispness) */}
      <g stroke={`url(#${gradEdge})`} strokeWidth="1.85" strokeLinecap="round">
        <line x1="20" y1="12.35" x2="29" y2="11.55" />
        <line x1="14.55" y1="19.85" x2="16.55" y2="28.65" />
        <line x1="31.55" y1="15.9" x2="21.75" y2="29.7" opacity="0.75" />
        <line x1="35.55" y1="17" x2="36.6" y2="27.8" opacity="0.82" />
        <line x1="24.4" y1="34" x2="32.85" y2="32.65" opacity="0.82" />
      </g>

      {/* Node 1: Top-Left Primary Target Focus */}
      <circle cx="13" cy="13" r="7" fill={`url(#${gradHalo})`} stroke="#10B981" strokeOpacity="0.45" strokeWidth="1.4" />
      <circle cx="13" cy="13" r="4.3" stroke="#10B981" strokeOpacity="0.85" strokeWidth="1.5" />
      <circle cx="13" cy="13" r="2.2" fill="#10B981" />

      {/* Node 2: Top-Right Teal Target Focus */}
      <circle cx="35" cy="11" r="6" fill={`url(#${gradHalo})`} stroke="#0D9488" strokeOpacity="0.48" strokeWidth="1.4" />
      <circle cx="35" cy="11" r="3.6" stroke="#0D9488" strokeOpacity="0.88" strokeWidth="1.45" />
      <circle cx="35" cy="11" r="1.9" fill="#0D9488" />

      {/* Node 3: Bottom-Left Emerald-Teal Target Focus */}
      <circle cx="18" cy="35" r="6.5" fill={`url(#${gradHalo})`} stroke={`url(#${gradAccent})`} strokeOpacity="0.52" strokeWidth="1.4" />
      <circle cx="18" cy="35" r="3.9" stroke="#10B981" strokeOpacity="0.85" strokeWidth="1.45" />
      <circle cx="18" cy="35" r="2" fill="#0D9488" />

      {/* Node 4: Bottom-Right Connecting Slate-Teal Node */}
      <circle cx="37" cy="32" r="4.2" fill="#475569" fillOpacity="0.16" stroke="#475569" strokeOpacity="0.78" strokeWidth="1.5" />
      <circle cx="37" cy="32" r="1.75" fill="#0D9488" />
    </svg>
  );
}
