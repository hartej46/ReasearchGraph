export const NODE_TYPE_STYLES = {
  paper: {
    label: 'Paper',
    purpose: 'Research source',
    accent: '#4F46E5',
    darkAccent: '#818CF8',
  },
  reference: {
    label: 'Reference',
    purpose: 'Supporting literature',
    accent: '#4F46E5',
    darkAccent: '#818CF8',
  },
  question: {
    label: 'Hypothesis',
    purpose: 'Research question',
    accent: '#7C3AED',
    darkAccent: '#A78BFA',
  },
  dataset: {
    label: 'Dataset',
    purpose: 'Research data',
    accent: '#0891B2',
    darkAccent: '#22D3EE',
  },
  experiment: {
    label: 'Experiment',
    purpose: 'Executable experiment',
    accent: '#B45309',
    darkAccent: '#FBBF24',
  },
  code: {
    label: 'Code',
    purpose: 'Implementation',
    accent: '#4F46E5',
    darkAccent: '#818CF8',
  },
  error_fix: {
    label: 'Fix',
    purpose: 'Error resolution',
    accent: '#BE123C',
    darkAccent: '#FB7185',
  },
  result: {
    label: 'Result',
    purpose: 'Experimental output',
    accent: '#15803D',
    darkAccent: '#4ADE80',
  },
  note: {
    label: 'Note',
    purpose: 'Human observation',
    accent: '#71717A',
    darkAccent: '#A1A1AA',
  },
  what_if: {
    label: 'Hypothesis',
    purpose: 'What-if branch',
    accent: '#B45309',
    darkAccent: '#FBBF24',
  },
  group: {
    label: 'Cluster',
    purpose: 'Topic group',
    accent: '#4F46E5',
    darkAccent: '#818CF8',
  },
};

export function getNodeTypeStyle(type) {
  return NODE_TYPE_STYLES[type] || NODE_TYPE_STYLES.note;
}

export function getNodeColor(type, theme = 'light') {
  const style = getNodeTypeStyle(type);
  if (theme === 'dark' && style.darkAccent) {
    return style.darkAccent;
  }
  return style.accent;
}
