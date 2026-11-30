import { useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  Check,
  CheckCircle2,
  Copy,
  Eye,
  EyeOff,
  Loader2,
  Lock,
  X,
} from 'lucide-react';
import {
  DEFAULT_OLLAMA_BASE_URL,
  PROVIDER_LIST,
  PROVIDERS,
  getLLMConfig,
  saveLLMConfig,
} from '../utils/llmConfig';

const API = import.meta.env.VITE_API_URL || '/api';
const CLOUDFLARED_CMD =
  'cloudflared tunnel --url http://localhost:11434 --http-host-header="localhost:11434"';
const CUSTOM_MODEL_OPTION = '__custom__';

export default function EngineModal({ onClose, onSaved }) {
  const initial = getLLMConfig();
  const initialProviderMeta = PROVIDERS[initial.provider] || PROVIDERS.ollama;
  const initialPresets = initialProviderMeta.models || [initialProviderMeta.defaultModel];
  const initialModel = initial.model || initialPresets[0] || initialProviderMeta.defaultModel;

  const [provider, setProvider] = useState(initial.provider);
  const [model, setModel] = useState(initialModel);
  const [isCustomModel, setIsCustomModel] = useState(!initialPresets.includes(initialModel));
  const [apiKey, setApiKey] = useState(initial.apiKey);
  const [baseUrl, setBaseUrl] = useState(initial.baseUrl || DEFAULT_OLLAMA_BASE_URL);
  const [showKey, setShowKey] = useState(false);
  const [copiedCmd, setCopiedCmd] = useState(false);
  const [isTesting, setIsTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const customModelInputRef = useRef(null);

  const activeProvider = PROVIDERS[provider] || PROVIDERS.ollama;
  const presetModels = activeProvider.models || [activeProvider.defaultModel];
  const showCustomInput = isCustomModel || !presetModels.includes(model);

  useEffect(() => {
    const onKeyDown = (e) => {
      if (e.key === 'Escape' && !isTesting) {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose, isTesting]);

  const handleSelectProvider = (nextId) => {
    const nextMeta = PROVIDERS[nextId] || PROVIDERS.ollama;
    const nextPresets = nextMeta.models || [nextMeta.defaultModel];
    setProvider(nextMeta.id);
    if (
      initial.provider === nextMeta.id &&
      initial.model &&
      !nextPresets.includes(initial.model)
    ) {
      setModel(initial.model);
      setIsCustomModel(true);
    } else {
      setModel(nextPresets[0] || nextMeta.defaultModel);
      setIsCustomModel(false);
    }
    setTestResult(null);
  };

  const handleSelectModelOption = (nextVal) => {
    setTestResult(null);
    if (nextVal === CUSTOM_MODEL_OPTION) {
      setIsCustomModel(true);
      if (presetModels.includes(model)) {
        setModel('');
      }
      requestAnimationFrame(() => customModelInputRef.current?.focus());
    } else {
      setIsCustomModel(false);
      setModel(nextVal);
    }
  };

  const handleTestConnection = async () => {
    if (isTesting) return;
    if (showCustomInput && !model.trim()) {
      setTestResult({
        ok: false,
        message: 'Enter a custom model ID or select a preset model.',
      });
      return;
    }
    if (activeProvider.requiresKey && !activeProvider.optionalKey && !apiKey.trim()) {
      setTestResult({
        ok: false,
        message: `Enter an API key for ${activeProvider.label} first.`,
      });
      return;
    }

    setIsTesting(true);
    setTestResult(null);
    const cleanedBaseUrl = baseUrl.trim().replace(/\/+$/, '');
    try {
      const res = await fetch(`${API}/llm/test`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: activeProvider.id,
          model: model.trim() || activeProvider.defaultModel,
          api_key: activeProvider.requiresKey ? apiKey.trim() : '',
          base_url: activeProvider.id === 'ollama' ? cleanedBaseUrl : '',
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data?.ok) {
        setTestResult({
          ok: false,
          message: data?.detail || 'Connection failed.',
        });
        return;
      }
      setTestResult({
        ok: true,
        message: 'Connected',
      });
    } catch {
      setTestResult({
        ok: false,
        message: 'Backend server unreachable.',
      });
    } finally {
      setIsTesting(false);
    }
  };

  const handleSave = (e) => {
    e.preventDefault();
    if (showCustomInput && !model.trim()) {
      setTestResult({
        ok: false,
        message: 'Enter a custom model ID or select a preset model.',
      });
      return;
    }
    if (activeProvider.requiresKey && !activeProvider.optionalKey && !apiKey.trim()) {
      setTestResult({
        ok: false,
        message: `Please enter an API key for ${activeProvider.label}.`,
      });
      return;
    }

    const saved = saveLLMConfig({
      provider: activeProvider.id,
      model: model.trim() || activeProvider.defaultModel,
      apiKey: activeProvider.requiresKey ? apiKey.trim() : '',
      baseUrl:
        activeProvider.id === 'ollama'
          ? baseUrl.trim().replace(/\/+$/, '') || DEFAULT_OLLAMA_BASE_URL
          : baseUrl,
    });
    onSaved?.(saved);
    onClose();
  };

  const handleCopyCloudflared = async () => {
    try {
      await navigator.clipboard.writeText(CLOUDFLARED_CMD);
      setCopiedCmd(true);
      setTimeout(() => setCopiedCmd(false), 1800);
    } catch {
      // Fallback ignored if clipboard blocked
    }
  };

  return (
    <div
      className="rg-modal-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget && !isTesting) {
          onClose();
        }
      }}
      role="presentation"
    >
      <div
        className="rg-modal-card rg-engine-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="rg-engine-modal-title"
      >
        <div className="rg-modal-header">
          <span className="rg-node-badge" data-node-type="experiment">
            LLM ENGINE
          </span>
          <button
            type="button"
            className="rg-inspector-close"
            onClick={onClose}
            disabled={isTesting}
            aria-label="Close engine modal"
          >
            <X size={15} strokeWidth={2} />
          </button>
        </div>

        <h2 id="rg-engine-modal-title" className="rg-modal-title">
          Configure AI Engine
        </h2>
        <p className="rg-engine-subtitle">
          Run 100% private with local Ollama or bring your own API key.
        </p>

        <form onSubmit={handleSave} className="rg-modal-form">
          <div className="rg-field">
            <span className="rg-field-label">Provider</span>
            <div className="rg-provider-grid" role="radiogroup" aria-label="LLM Provider">
              {PROVIDER_LIST.map((item) => {
                const isSelected = item.id === provider;
                return (
                  <button
                    key={item.id}
                    type="button"
                    role="radio"
                    aria-checked={isSelected}
                    className={`rg-provider-pill ${isSelected ? 'is-active' : ''}`}
                    onClick={() => handleSelectProvider(item.id)}
                    disabled={isTesting}
                  >
                    {item.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="rg-field">
            <label htmlFor="rg-engine-model-select" className="rg-field-label">
              Model Name
            </label>
            <select
              id="rg-engine-model-select"
              className="rg-input rg-input-mono"
              value={showCustomInput ? CUSTOM_MODEL_OPTION : model}
              onChange={(e) => handleSelectModelOption(e.target.value)}
              disabled={isTesting}
            >
              {presetModels.map((preset) => (
                <option key={preset} value={preset}>
                  {preset}
                </option>
              ))}
              <option value={CUSTOM_MODEL_OPTION}>Custom model...</option>
            </select>
            {showCustomInput && (
              <input
                ref={customModelInputRef}
                id="rg-engine-model"
                type="text"
                className="rg-input rg-input-mono"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder={`Enter custom model ID (e.g., ${activeProvider.defaultModel})`}
                aria-label="Custom model ID"
                disabled={isTesting}
              />
            )}
          </div>

          {activeProvider.id === 'ollama' && (
            <div className="rg-field">
              <label htmlFor="rg-engine-base-url" className="rg-field-label">
                Ollama Base URL
              </label>
              <input
                id="rg-engine-base-url"
                type="text"
                className="rg-input rg-input-mono"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="http://localhost:11434 or https://xxxx.trycloudflare.com"
                disabled={isTesting}
              />
              <div className="rg-engine-helper">
                <p className="rg-engine-helper-label">
                  Using the deployed site with your local Ollama? Run this in your terminal and paste the generated URL above:
                </p>
                <div className="rg-engine-code-row">
                  <code className="rg-engine-code">{CLOUDFLARED_CMD}</code>
                  <button
                    type="button"
                    className="rg-engine-copy-btn"
                    onClick={handleCopyCloudflared}
                    aria-label={copiedCmd ? 'Copied cloudflared command' : 'Copy cloudflared command'}
                    title={copiedCmd ? 'Copied!' : 'Copy command'}
                  >
                    {copiedCmd ? (
                      <Check size={13} strokeWidth={2} />
                    ) : (
                      <Copy size={13} strokeWidth={1.75} />
                    )}
                  </button>
                </div>
              </div>
            </div>
          )}

          {activeProvider.requiresKey && (
            <div className="rg-field">
              <label htmlFor="rg-engine-key" className="rg-field-label">
                API Key
              </label>
              <div className="rg-password-wrap">
                <input
                  id="rg-engine-key"
                  type={showKey ? 'text' : 'password'}
                  className="rg-input rg-input-mono rg-password-input"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder={
                    activeProvider.id === 'groq'
                      ? 'Optional — leave blank to use the built-in demo key, or paste your own Groq key.'
                      : `Paste your ${activeProvider.label} API key`
                  }
                  autoComplete="off"
                  disabled={isTesting}
                />
                <button
                  type="button"
                  className="rg-password-toggle"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => setShowKey((prev) => !prev)}
                  aria-label={showKey ? 'Hide API key' : 'Show API key'}
                  title={showKey ? 'Hide API key' : 'Show API key'}
                  disabled={isTesting}
                >
                  {showKey ? (
                    <EyeOff size={15} strokeWidth={1.75} />
                  ) : (
                    <Eye size={15} strokeWidth={1.75} />
                  )}
                </button>
              </div>
              <p className="rg-engine-note">
                <Lock size={12} strokeWidth={1.85} aria-hidden="true" />
                <span>
                  {activeProvider.id === 'groq'
                    ? 'Optional — leave blank to use the built-in demo key, or paste your own Groq key.'
                    : 'Stored locally in your browser. Never saved to our database.'}
                </span>
              </p>
            </div>
          )}

          {testResult && (
            <div
              className={`rg-test-status ${testResult.ok ? 'is-ok' : 'is-err'}`}
              role="status"
            >
              {testResult.ok ? (
                <CheckCircle2 size={14} strokeWidth={2} aria-hidden="true" />
              ) : (
                <AlertCircle size={14} strokeWidth={2} aria-hidden="true" />
              )}
              <span>{testResult.message}</span>
            </div>
          )}

          <div className="rg-engine-footer">
            <button
              type="button"
              className="rg-btn rg-btn-secondary"
              onClick={handleTestConnection}
              disabled={isTesting}
            >
              {isTesting ? (
                <>
                  <Loader2 size={14} strokeWidth={2} className="rg-spin" />
                  <span>Testing...</span>
                </>
              ) : (
                <span>Test Connection</span>
              )}
            </button>

            <div className="rg-engine-footer-right">
              <button
                type="button"
                className="rg-btn rg-btn-secondary"
                onClick={onClose}
                disabled={isTesting}
              >
                Cancel
              </button>
              <button
                type="submit"
                className="rg-btn rg-btn-accent"
                disabled={isTesting}
              >
                Save Engine
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
