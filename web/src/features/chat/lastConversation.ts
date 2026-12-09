/**
 * The conversation each user had open last, per browser, so coming back to the chat page
 * (from another page, or after closing the tab) shows it again instead of an empty chat.
 * Kept in localStorage when it is available; private windows may refuse it, and then the
 * chat simply starts empty.
 */
const PREFIX = "t2s.chat.last:";

export function rememberedConversation(userId: string | undefined): string | null {
  if (!userId) return null;
  try {
    return globalThis.localStorage?.getItem(PREFIX + userId) ?? null;
  } catch {
    return null;
  }
}

export function rememberConversation(userId: string | undefined, sessionId: string | null): void {
  if (!userId) return;
  try {
    if (sessionId) globalThis.localStorage?.setItem(PREFIX + userId, sessionId);
    else globalThis.localStorage?.removeItem(PREFIX + userId);
  } catch {
    // storage refused: the page still works, it just won't remember
  }
}
