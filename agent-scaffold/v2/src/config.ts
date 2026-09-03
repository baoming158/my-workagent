import * as dotenv from 'dotenv';
import * as os from 'os';
import * as path from 'path';
import * as fs from 'fs';

// 默认值（兜底常量；真实值来自环境变量 / .env / 设置抽屉）
export const DEFAULT_BASE_URL = 'https://api.siliconflow.cn/v1';
export const DEFAULT_MODEL = 'deepseek-ai/DeepSeek-V3';
// 多模态（vision）默认模型：用户发图时自动用此模型（仍走同一 base_url）。
// 注意：Qwen2-VL-72B / Qwen2.5-VL-72B 系列已停用；改用当前硅基流动主推的 Qwen3-VL 系列。
// 8B 版本最便宜稳定；32B-Instruct 效果更好但较贵。用户可在 ⚙ 设置自行覆盖。
export const DEFAULT_VISION_MODEL = 'Qwen/Qwen3-VL-8B-Instruct';

// 跨平台用户数据目录（对标 launcher.py 的 get_app_support_dir）
export const APP_SUPPORT_DIR = path.join(
  process.env.LOCALAPPDATA || os.homedir(),
  'MiniAgentWorkbench'
);
export const SCREENSHOTS_DIR = path.join(APP_SUPPORT_DIR, 'screenshots');

/**
 * .env 的候选路径（按优先级）。对标 V1 launcher.py 的 _resolve_env_path：
 * 优先安装/项目目录，不可写时回退用户目录，最后回退临时目录。
 * 某些受控环境（沙箱 / 只读策略）对 AppData 写入会抛 EPERM，必须逐个探测。
 */
export const ENV_CANDIDATES: string[] = [
  path.join(APP_SUPPORT_DIR, '.env'),
  path.join(process.cwd(), '.env'),
  path.join(os.tmpdir(), 'MiniAgentWorkbench', '.env'),
];

// 手动按 ENV_CANDIDATES 顺序加载 .env：dotenv.config() 默认读 cwd，对打包后的 exe（cwd=exe 目录）
// 永远拿不到真正的用户配置。这里穷举 3 个候选路径，命中第一个即可，并把 ENV_PATH 设为它。
function loadEnvFromCandidates(): void {
  for (const p of ENV_CANDIDATES) {
    try {
      if (!fs.existsSync(p)) continue;
      const r = dotenv.config({ path: p });
      if (!r.error) {
        // dotenv 已自动写入 process.env；只要改过任何变量就视为命中
        if (r.parsed && Object.keys(r.parsed).length > 0) {
          (process as any).__ENV_PATH__ = p;
          return;
        }
      }
    } catch {}
  }
  // 都没命中也尝试一次 cwd，作为最后的兜底
  dotenv.config();
  (process as any).__ENV_PATH__ = path.join(process.cwd(), '.env');
}
loadEnvFromCandidates();

export const OPENAI_API_KEY = process.env.OPENAI_API_KEY || '';
export const LLM_BASE_URL = process.env.OPENAI_BASE_URL || DEFAULT_BASE_URL;
export const LLM_MODEL = process.env.MODEL || DEFAULT_MODEL;
export const LLM_VISION_MODEL = process.env.VISION_MODEL || DEFAULT_VISION_MODEL;

/** 旧字段：保留兼容。引擎层已统一改用 resolveUseMock() */
export const USE_MOCK = (process.env.USE_MOCK || '0') === '1';

/**
 * Key 消毒：历史上 /api/config 曾把前端传的 null 原样写成字面量 "null" 进 .env，
 * 导致后续所有请求 401（UI 却显示「API 已配置」——典型的显示/真相不一致）。
 * 这里统一把占位值/空串/过短值视为「未配置」，让引擎自动回落演示模式而不是硬报 401。
 */
const INVALID_KEY_PLACEHOLDERS = ['null', 'undefined', 'none', 'nan', 'sk-', 'false', '0'];
export function sanitizeApiKey(raw?: string): string {
  const v = (raw ?? '').trim();
  if (!v) return '';
  if (INVALID_KEY_PLACEHOLDERS.includes(v.toLowerCase())) return '';
  if (v.length < 8) return '';
  return v;
}

/**
 * 决定是否走 mock 引擎。语义：
 * 1. 用户显式 USE_MOCK=1 → mock（reason=explicit_env）
 * 2. 用户显式 USE_MOCK=0 → 真实引擎（reason=env_off）；Key 被判定为占位值时仍回落 mock（reason=invalid_api_key）
 * 3. 没设 USE_MOCK 但 OPENAI_API_KEY 为空 → 自动 mock（reason=no_api_key，开箱即用）
 * 4. 没设 USE_MOCK 也有合法 API Key → 真实引擎（reason=api_key_present）
 *
 * 这样新装用户即使没配 Key 也能开箱看到完整对话效果；填了真 Key 自动升级。
 */
export function resolveUseMock(): { useMock: boolean; reason: 'explicit_env' | 'env_off' | 'no_api_key' | 'invalid_api_key' | 'api_key_present' } {
  const raw = (process.env.USE_MOCK || '').trim();
  if (raw === '1') return { useMock: true, reason: 'explicit_env' };
  if (raw === '0') {
    if (!sanitizeApiKey(process.env.OPENAI_API_KEY)) return { useMock: true, reason: 'invalid_api_key' };
    return { useMock: false, reason: 'env_off' };
  }
  if (!sanitizeApiKey(process.env.OPENAI_API_KEY)) return { useMock: true, reason: 'no_api_key' };
  return { useMock: false, reason: 'api_key_present' };
}
export const MAX_STEPS = parseInt(process.env.MAX_STEPS || '12', 10);
export const TOOL_TIMEOUT = parseInt(process.env.TOOL_TIMEOUT || '10', 10);
// 版本号运行时从 package.json 读取（build/ 上一级即项目根；asar 内 package.json 同样可读），避免改版忘改这里
export const VERSION = (() => {
  try {
    return JSON.parse(require('fs').readFileSync(path.join(__dirname, '..', 'package.json'), 'utf-8')).version || '2.0.0';
  } catch { return '2.0.0'; }
})();

export const IS_MAC = process.platform === 'darwin';
export const IS_WIN = process.platform === 'win32';

// 跨平台用户数据目录（对标 launcher.py 的 get_app_support_dir）
export const APP_SUPPORT_DIR = path.join(
  process.env.LOCALAPPDATA || os.homedir(),
  'MiniAgentWorkbench'
);
export const SCREENSHOTS_DIR = path.join(APP_SUPPORT_DIR, 'screenshots');

/**
 * .env 的候选路径（按优先级）。对标 V1 launcher.py 的 _resolve_env_path：
 * 优先安装/项目目录，不可写时回退用户目录，最后回退临时目录。
 * 某些受控环境（沙箱 / 只读策略）对 AppData 写入会抛 EPERM，必须逐个探测。
 */
export const ENV_CANDIDATES: string[] = [
  path.join(APP_SUPPORT_DIR, '.env'),
  path.join(process.cwd(), '.env'),
  path.join(os.tmpdir(), 'MiniAgentWorkbench', '.env'),
];

function isWritableDir(dir: string): boolean {
  try {
    fs.mkdirSync(dir, { recursive: true });
    const probe = path.join(dir, '.write_probe');
    fs.writeFileSync(probe, '1', 'utf-8');
    fs.unlinkSync(probe);
    return true;
  } catch {
    return false;
  }
}

/** 选出第一个可写的 .env 路径；全不可写则返回最后一个候选（由调用方捕获异常） */
export function resolveEnvPath(): string {
  for (const p of ENV_CANDIDATES) {
    if (isWritableDir(path.dirname(p))) return p;
  }
  return ENV_CANDIDATES[ENV_CANDIDATES.length - 1];
}

/** 真实加载到的 .env 路径（loadEnvFromCandidates 写入），可能与 resolveEnvPath 不同 */
export const ENV_PATH: string = ((process as any).__ENV_PATH__ as string) || resolveEnvPath();

try {
  fs.mkdirSync(SCREENSHOTS_DIR, { recursive: true });
} catch {}

export function maskKey(k: string): string {
  if (!k || k.length < 8) return '';
  return k.slice(0, 3) + '••••••••' + k.slice(-4);
}
