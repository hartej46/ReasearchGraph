export const LLM_STORAGE_KEY = 'rg_llm_config';
export const DEFAULT_OLLAMA_BASE_URL = 'http://localhost:11434';

export const PROVIDERS = {
  ollama: {
    id: 'ollama',
    label: 'Local Llama',
    shortLabel: 'Local Llama',
    defaultModel: 'llama3.2',
    requiresKey: false,
  },
  gemini: {
    id: 'gemini',
    label: 'Google Gemini',
    shortLabel: 'Gemini',
    defaultModel: 'gemini-2.5-flash',
    requiresKey: true,
  },
  openai: {
    id: 'openai',
    label: 'OpenAI',
    shortLabel: 'OpenAI',
    defaultModel: 'gpt-4o-mini',
    requiresKey: true,
  },
  anthropic: {
    id: 'anthropic',
    label: 'Anthropic',
    shortLabel: 'Anthropic',
    defaultModel: 'claude-3-5-sonnet-latest',
    requiresKey: true,
  },
  openrouter: {
    id: 'openrouter',
    label: 'OpenRouter',
    shortLabel: 'OpenRouter',
    defaultModel: 'meta-llama/llama-3.3-70b-instruct',
    requiresKey: true,
  },
};

export const PROVIDER_LIST = Object.values(PROVIDERS);

function normalizeBaseUrl(raw) {
  if (typeof raw !== 'string') return DEFAULT_OLLAMA_BASE_URL;
  const trimmed = raw.trim().replace(/\/+$/, '');
  return trimmed || DEFAULT_OLLAMA_BASE_URL;
}

export function getLLMConfig() {
  try {
    const raw = localStorage.getItem(LLM_STORAGE_KEY);
    if (!raw) {
      return {
        provider: 'gemini',
        model: PROVIDERS.gemini.defaultModel,
        apiKey: '',
        baseUrl: DEFAULT_OLLAMA_BASE_URL,
      };
    }
    const parsed = JSON.parse(raw);
    const provider = parsed?.provider && PROVIDERS[parsed.provider] ? parsed.provider : 'ollama';
    const fallbackModel = PROVIDERS[provider].defaultModel;
    const rawModel =
      typeof parsed?.model === 'string' && parsed.model.trim()
        ? parsed.model.trim()
        : fallbackModel;
    const model =
      provider === 'gemini' && (rawModel === 'gemini-3.8-flash' || rawModel === 'gemini-2.0-flash')
        ? fallbackModel
        : rawModel;
    const apiKey =
      typeof parsed?.apiKey === 'string'
        ? parsed.apiKey
        : typeof parsed?.api_key === 'string'
          ? parsed.api_key
          : '';
    const baseUrl = normalizeBaseUrl(parsed?.baseUrl ?? parsed?.base_url);
    return { provider, model, apiKey, baseUrl };
  } catch {
    return {
      provider: 'gemini',
      model: PROVIDERS.gemini.defaultModel,
      apiKey: '',
      baseUrl: DEFAULT_OLLAMA_BASE_URL,
    };
  }
}

export function saveLLMConfig(config) {
  const provider = config?.provider && PROVIDERS[config.provider] ? config.provider : 'ollama';
  const fallbackModel = PROVIDERS[provider].defaultModel;
  const model =
    typeof config?.model === 'string' && config.model.trim()
      ? config.model.trim()
      : fallbackModel;
  const apiKey = PROVIDERS[provider].requiresKey && typeof config?.apiKey === 'string'
    ? config.apiKey.trim()
    : '';
  const baseUrl = normalizeBaseUrl(config?.baseUrl ?? config?.base_url);

  const normalized = { provider, model, apiKey, baseUrl };
  try {
    localStorage.setItem(LLM_STORAGE_KEY, JSON.stringify(normalized));
  } catch {
    // ignore storage errors
  }
  return normalized;
}

export function getLLMHeaders() {
  const cfg = getLLMConfig();
  const headers = {
    'X-LLM-Provider': cfg.provider,
    'X-LLM-Model': cfg.model,
    'X-LLM-API-Key': cfg.apiKey || '',
  };
  if (cfg.provider === 'ollama') {
    headers['X-LLM-Base-URL'] = cfg.baseUrl || '';
  }
  return headers;
}
