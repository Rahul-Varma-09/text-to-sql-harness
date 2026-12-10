import { useEffect, useMemo, useState } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import type { BoardTask } from "../admin/api";
import { readSse } from "../chat/stream";

export type Connection = "connecting" | "live" | "lost";

/**
 * The task board, live: one POST stream from the admin API (``snapshot`` first, then a
 * ``task`` event per change). A dropped stream reconnects after UI_POLL_INTERVAL_MS and the
 * snapshot that opens the new stream replaces what was shown, so nothing is missed.
 */
export function useTaskBoard(): { tasks: BoardTask[]; connection: Connection } {
  const api = useApi();
  const { ui } = useConfig();
  const [tasks, setTasks] = useState<Map<string, BoardTask>>(new Map());
  const [connection, setConnection] = useState<Connection>("connecting");

  useEffect(() => {
    const abort = new AbortController();
    let retry: ReturnType<typeof setTimeout> | undefined;

    const connect = async () => {
      try {
        const response = await api.stream(
          "admin",
          "tasks/stream",
          {},
          abort.signal,
        );
        if (!response.body) throw new Error("no body");
        for await (const message of readSse(response.body)) {
          if (message.event === "snapshot") {
            const snapshot = JSON.parse(message.data) as BoardTask[];
            setTasks(new Map(snapshot.map((t) => [t.task_id, t])));
            setConnection("live");
          } else if (message.event === "task") {
            const task = JSON.parse(message.data) as BoardTask;
            setTasks((current) => new Map(current).set(task.task_id, task));
          }
        }
        if (!abort.signal.aborted) throw new Error("the stream ended");
      } catch {
        if (abort.signal.aborted) return;
        setConnection("lost");
        retry = setTimeout(() => void connect(), ui.pollIntervalMs);
      }
    };
    void connect();
    return () => {
      abort.abort();
      clearTimeout(retry);
    };
  }, [api, ui.pollIntervalMs]);

  const sorted = useMemo(
    () =>
      [...tasks.values()].sort((a, b) =>
        b.submitted_at.localeCompare(a.submitted_at),
      ),
    [tasks],
  );
  return { tasks: sorted, connection };
}
