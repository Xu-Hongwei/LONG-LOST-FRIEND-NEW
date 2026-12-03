import { ApiError, request } from '../../lib/apiClient';
import type { ChatResponse } from '../../types';

type PendingSend = { request_key: string; message: string; retry_attempt?: string };
export type SendStatus = { request_key: string; status: 'processing' | 'succeeded' | 'failed' | 'interrupted';
  attempt_id: string; postprocess_status: string; response: ChatResponse | null };
const keyFor = (owner: string, session: string) => `campus.pending-send:${JSON.stringify([owner, session])}`;
function read(owner: string, session: string): PendingSend | null {
  const raw = localStorage.getItem(keyFor(owner, session));
  if (!raw || raw === 'null') return null;
  const value = JSON.parse(raw);
  if (!value || typeof value.request_key !== 'string' || typeof value.message !== 'string')
    throw new Error('发送恢复记录无法读取，请保留本机记录并核对会话。');
  return value;
}
function write(owner: string, session: string, value: PendingSend | null) {
  localStorage.setItem(keyFor(owner, session), JSON.stringify(value));
}
export function acknowledgeSend(owner: string, session: string, expected: string) {
  if (read(owner, session)?.request_key === expected) write(owner, session, null);
}
export async function getSendStatus(owner: string, session: string, key: string) {
  return request<SendStatus>(`/api/sessions/${encodeURIComponent(session)}/requests/${encodeURIComponent(key)}?visitor_id=${encodeURIComponent(owner)}`);
}
export async function recoverSend(owner: string, session: string) {
  const pending = read(owner, session);
  if (!pending) return null;
  try {
    const status = await getSendStatus(owner, session, pending.request_key);
    if (status.status === 'failed' || status.status === 'interrupted') {
      if (read(owner, session)?.request_key === pending.request_key)
        write(owner, session, { ...pending, retry_attempt: status.attempt_id });
    }
    return { ...status, message: pending.message };
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return { status: 'not_sent' as const, message: pending.message };
    throw error;
  }
}

export async function sendWithReceipt(owner: string, session: string, message: string): Promise<ChatResponse> {
  let pending = read(owner, session);
  if (pending) {
    const state = await recoverSend(owner, session);
    if (state?.status === 'processing') throw new Error('上一条消息仍在处理，请稍后重新加载。');
    if (state?.status === 'succeeded') {
      acknowledgeSend(owner, session, pending.request_key);
      if (pending.message === message && state.response) return state.response;
    }
    pending = read(owner, session);
  }
  if (!pending || pending.message !== message) pending = { request_key: crypto.randomUUID(), message };
  write(owner, session, pending); // Persist before sending; storage failure must not dispatch.
  let response: ChatResponse | SendStatus;
  try {
    response = await request<ChatResponse | SendStatus>('/api/chat/send', { method: 'POST',
      body: JSON.stringify({ visitor_id: owner, session_id: session, ...pending }) }, { showServerDetail: true });
  } catch (error) {
    try {
      const status = await getSendStatus(owner, session, pending.request_key);
      if (status.status === 'succeeded' && status.response) {
        acknowledgeSend(owner, session, pending.request_key);
        return status.response;
      }
    } catch { /* Keep the recovery record when status cannot be confirmed. */ }
    throw error;
  }
  if ('status' in response) {
    if (response.status !== 'succeeded' || !response.response)
      throw new Error(response.status === 'processing' ? '消息仍在处理，请稍后重新加载。' : '请求已中断或失败，请重新加载后明确重试。');
    response = response.response;
  }
  acknowledgeSend(owner, session, pending.request_key);
  return response;
}
