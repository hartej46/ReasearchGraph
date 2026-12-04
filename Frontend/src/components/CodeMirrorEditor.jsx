import React, { useEffect, useRef } from 'react';
import { basicSetup } from 'codemirror';
import { EditorState, Compartment } from '@codemirror/state';
import { EditorView, keymap } from '@codemirror/view';
import { indentWithTab } from '@codemirror/commands';
import { python } from '@codemirror/lang-python';
import { json } from '@codemirror/lang-json';
import { markdown } from '@codemirror/lang-markdown';
import { oneDark } from '@codemirror/theme-one-dark';

const lightEditorTheme = EditorView.theme(
  {
    '&': {
      height: '100%',
      fontSize: '12.5px',
      backgroundColor: 'var(--bg-canvas, #FFFFFF)',
      color: 'var(--text-ink, #18181B)',
      fontFamily: 'var(--font-mono, monospace)',
    },
    '.cm-scroller': {
      overflow: 'auto',
      lineHeight: '1.6',
      fontFamily: 'var(--font-mono, monospace)',
    },
    '.cm-gutters': {
      backgroundColor: 'var(--bg-subtle, #FAFAFA)',
      color: 'var(--text-muted, #71717A)',
      borderRight: '1px solid var(--border-paper, #E4E4E7)',
      minWidth: '44px',
    },
    '.cm-activeLine': {
      backgroundColor: 'rgba(79, 70, 229, 0.045)',
    },
    '.cm-activeLineGutter': {
      backgroundColor: 'rgba(79, 70, 229, 0.08)',
      color: 'var(--text-ink, #18181B)',
    },
    '&.cm-focused': {
      outline: 'none',
    },
  },
  { dark: false }
);

const darkLayoutTheme = EditorView.theme(
  {
    '&': {
      height: '100%',
      fontSize: '12.5px',
      fontFamily: 'var(--font-mono, monospace)',
    },
    '.cm-scroller': {
      overflow: 'auto',
      lineHeight: '1.6',
      fontFamily: 'var(--font-mono, monospace)',
    },
    '&.cm-focused': {
      outline: 'none',
    },
  },
  { dark: true }
);

function getLanguageExtension(filename = '') {
  const lower = String(filename).toLowerCase();
  if (lower.endsWith('.py')) return python();
  if (lower.endsWith('.json')) return json();
  if (lower.endsWith('.md')) return markdown();
  return [];
}

export default function CodeMirrorEditor({
  value = '',
  filename = 'main.py',
  theme = 'light',
  onChange,
  onSave,
}) {
  const hostRef = useRef(null);
  const viewRef = useRef(null);
  const langCompartment = useRef(new Compartment()).current;
  const themeCompartment = useRef(new Compartment()).current;
  const onChangeRef = useRef(onChange);
  const onSaveRef = useRef(onSave);

  useEffect(() => {
    onChangeRef.current = onChange;
  }, [onChange]);

  useEffect(() => {
    onSaveRef.current = onSave;
  }, [onSave]);

  useEffect(() => {
    if (!hostRef.current) return undefined;

    const saveKeymap = keymap.of([
      {
        key: 'Mod-s',
        run: () => {
          onSaveRef.current?.();
          return true;
        },
      },
      indentWithTab,
    ]);

    const state = EditorState.create({
      doc: value || '',
      extensions: [
        basicSetup,
        saveKeymap,
        langCompartment.of(getLanguageExtension(filename)),
        themeCompartment.of(theme === 'dark' ? [oneDark, darkLayoutTheme] : lightEditorTheme),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) {
            onChangeRef.current?.(update.state.doc.toString());
          }
        }),
      ],
    });

    const view = new EditorView({
      state,
      parent: hostRef.current,
    });
    viewRef.current = view;

    return () => {
      view.destroy();
      viewRef.current = null;
    };
  }, [filename]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: langCompartment.reconfigure(getLanguageExtension(filename)),
    });
  }, [filename, langCompartment]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: themeCompartment.reconfigure(
        theme === 'dark' ? [oneDark, darkLayoutTheme] : lightEditorTheme
      ),
    });
  }, [theme, themeCompartment]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const current = view.state.doc.toString();
    if (value !== current) {
      view.dispatch({
        changes: { from: 0, to: current.length, insert: value || '' },
      });
    }
  }, [value]);

  return (
    <div
      ref={hostRef}
      className="rg-sandbox-cm-host"
      aria-label={`Code editor for ${filename}`}
    />
  );
}
