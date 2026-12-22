import { api } from "./client";
import { getAccessToken } from "./client";

export interface ChatMessage {
  role: "user" | "assistant" | "tool";
  content: string;
}

export interface ChatResponse {
  session_id: string;
  message: string;
  history: ChatMessage[];
}

export interface ChatSessionSummary {
  id: string;
  title: string | null;
  updated_at: string | null;
}

export interface ChatSessionDetail extends ChatSessionSummary {
  messages: ChatMessage[];
}

// The open chat's id survives a page reload in this tab (sessionStorage:
// gone when the tab closes, and cleared on sign-out). The server only
// returns a chat to the person who started it.
const CURRENT_KEY = "chat.currentSession";

export const currentChat = {
  get: (): string | undefined => sessionStorage.getItem(CURRENT_KEY) ?? undefined,
  set: (id: string | undefined) => {
    if (id) sessionStorage.setItem(CURRENT_KEY, id);
    else sessionStorage.removeItem(CURRENT_KEY);
  },
};

// The chat endpoints answer without the { data } envelope.
const unwrap = <T,>(res: unknown): T => ((res as { data?: T })?.data ?? res) as T;

export async function listChats(): Promise<ChatSessionSummary[]> {
  return unwrap<ChatSessionSummary[]>(await api.get("/chat/sessions"));
}

export async function getChat(id: string): Promise<ChatSessionDetail> {
  return unwrap<ChatSessionDetail>(await api.get(`/chat/sessions/${encodeURIComponent(id)}`));
}

export async function deleteChat(id: string): Promise<void> {
  await api.request(`/chat/sessions/${encodeURIComponent(id)}`, "DELETE");
}

export async function sendMessage(message: string, sessionId?: string): Promise<ChatResponse> {
  const response = await api.post<any>("/chat/", {
    message,
    session_id: sessionId || null,
  });
  
  // client.ts unwraps the { data: ... } envelope for us if it exists,
  // but if the backend didn't wrap it, it just returns the raw object.
  // We handle both safely here:
  const data = response.data || response;
  
  if (!data.history) {
      console.error("Malformed response from server:", data);
      throw new Error("Malformed response");
  }
  
  return data;
}

/**
 * Stream the assistant reply token-by-token via Server-Sent Events.
 *
 * Calls `onToken` for every token fragment so the UI can display a
 * typing effect.  Returns the full reply text and session_id when the
 * stream finishes.
 */
export async function sendMessageStream(
  message: string,
  sessionId: string | undefined,
  onToken: (token: string) => void,
): Promise<{ session_id: string; full_reply: string }> {
  const token = getAccessToken();
  const res = await fetch("/api/chat/stream", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ message, session_id: sessionId || null }),
  });

  if (!res.ok) {
    throw new Error(`Stream request failed: ${res.status}`);
  }

  const reader = res.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let sessionIdResult = sessionId || "";
  let fullReply = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    // SSE lines are separated by double newlines
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";

    for (const part of parts) {
      const line = part.trim();
      if (!line.startsWith("data: ")) continue;
      try {
        const payload = JSON.parse(line.slice(6));
        if (payload.done) {
          fullReply = payload.full_reply || fullReply;
          sessionIdResult = payload.session_id || sessionIdResult;
        } else if (payload.token) {
          onToken(payload.token);
        }
      } catch {
        // skip malformed SSE lines
      }
    }
  }

  return { session_id: sessionIdResult, full_reply: fullReply || "I could not generate a response." };
}

