export const LLM_STORAGE_KEY = 'rg_llm_config';
export const DEFAULT_OLLAMA_BASE_URL = 'http://localhost:11434';

export const PROVIDERS = {
  groq: {
    id: 'groq',
    label: 'Groq (Free Demo)',
    shortLabel: 'Groq',
    defaultModel: 'openai/gpt-oss-120b',
    models: ['openai/gpt-oss-120b', 'openai/gpt-oss-20b', 'qwen/qwen3.8-27b'],
    requiresKey: true,
    optionalKey: true,
  },
  ollama: {
    id: 'ollama',
    label: 'Local Llama',
    shortLabel: 'Local Llama',
    defaultModel: 'llama3.2',
    models: ['llama3.2', 'qwen2.5-coder:7b', 'deepseek-r1:8b', 'mistral'],
    requiresKey: false,
  },
  gemini: {
    id: 'gemini',
    label: 'Google Gemini',
    shortLabel: 'Gemini',
    defaultModel: 'gemini-3.8-flash',
    models: ['gemini-3.8-flash', 'gemini-2.5-pro', 'gemini-2.0-flash'],
    requiresKey: true,
  },
  openai: {
    id: 'openai',
    label: 'OpenAI',
    shortLabel: 'OpenAI',
    defaultModel: 'gpt-4o-mini',
    models: ['gpt-4o-mini', 'gpt-4o', 'o3-mini'],
    requiresKey: true,
  },
  anthropic: {
    id: 'anthropic',
    label: 'Anthropic',
    shortLabel: 'Anthropic',
    defaultModel: 'claude-3-5-sonnet-latest',
    models: ['claude-3-5-sonnet-latest', 'claude-3-5-haiku-latest'],
    requiresKey: true,
  },
  openrouter: {
    id: 'openrouter',
    label: 'OpenRouter',
    shortLabel: 'OpenRouter',
    defaultModel: 'meta-llama/llama-3.3-70b-instruct',
    models: [
      'meta-llama/llama-3.3-70b-instruct',
      'deepseek/deepseek-chat',
      'anthropic/claude-3.5-sonnet',
      'google/gemini-2.5-pro',
    ],
    requiresKey: true,
  },
};

export const PROVIDER_LIST = Object.values(PROVIDERS);

function normalizeBaseUrl(raw) {
  if (typeof raw !== 'string') return DEFAULT_OLLAMA_BASE_URL;
  const trimmed = raw.trim().replace(/\/+$/, '');
  return trimmed || DEFAULT_OLLAMA_BASE_URL;
}

const STALE_GROQ_MODELS = new Set([
  'llama-3.3-70b-versatile',
  'llama-3.1-8b-instant',
  'qwen/qwen3-32b',
]);

export function getLLMConfig() {
  try {
    const raw = localStorage.getItem(LLM_STORAGE_KEY);
    if (!raw) {
      return {
        provider: 'groq',
        model: PROVIDERS.groq.defaultModel,
        apiKey: '',
        baseUrl: '',
      };
    }
    const parsed = JSON.parse(raw);
    const provider = parsed?.provider && PROVIDERS[parsed.provider] ? parsed.provider : 'groq';
    const fallbackModel = PROVIDERS[provider].defaultModel;
    const rawModel =
      typeof parsed?.model === 'string' && parsed.model.trim()
        ? parsed.model.trim()
        : fallbackModel;
    const model =
      (provider === 'gemini' && rawModel === 'gemini-2.5-flash') ||
      (provider === 'groq' && STALE_GROQ_MODELS.has(rawModel))
        ? fallbackModel
        : rawModel;
    const apiKey =
      typeof parsed?.apiKey === 'string'
        ? parsed.apiKey
        : typeof parsed?.api_key === 'string'
          ? parsed.api_key
          : '';
    const rawBase = parsed?.baseUrl ?? parsed?.base_url;
    const baseUrl =
      provider === 'ollama'
        ? normalizeBaseUrl(rawBase)
        : typeof rawBase === 'string'
          ? rawBase.trim().replace(/\/+$/, '')
          : '';
    return { provider, model, apiKey, baseUrl };
  } catch {
    return {
      provider: 'groq',
      model: PROVIDERS.groq.defaultModel,
      apiKey: '',
      baseUrl: '',
    };
  }
}

export function saveLLMConfig(config) {
  const provider = config?.provider && PROVIDERS[config.provider] ? config.provider : 'groq';
  const fallbackModel = PROVIDERS[provider].defaultModel;
  const model =
    typeof config?.model === 'string' && config.model.trim()
      ? config.model.trim()
      : fallbackModel;
  const apiKey = PROVIDERS[provider].requiresKey && typeof config?.apiKey === 'string'
    ? config.apiKey.trim()
    : '';
  const rawBase = config?.baseUrl ?? config?.base_url;
  const baseUrl =
    provider === 'ollama'
      ? normalizeBaseUrl(rawBase)
      : typeof rawBase === 'string'
        ? rawBase.trim().replace(/\/+$/, '')
        : '';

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
