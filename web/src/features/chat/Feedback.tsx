/**
 * Feedback on an answer (P4.4): thumbs up or down, and with a thumbs down an optional note on
 * what the answer should have been. It is sent at once to
 * ``ROUTE_SESSIONS/{session}/turns/{n}/feedback`` and recorded as runtime feedback; the
 * latest rating counts, so a user can change their mind.
 */
import { Check, ThumbsDown, ThumbsUp } from "lucide-react";
import { useState } from "react";

import { useApi } from "../../api";
import { Button, cx, errorText, subPath } from "../../ui";
import type { Rating } from "./types";

/** The body of a feedback request: a correction only with a thumbs down, trimmed, if any. */
export function feedbackRequest(rating: Rating, correction = ""): { rating: Rating; correction?: string } {
  const text = correction.trim();
  return rating === "down" && text ? { rating, correction: text } : { rating };
}

type Stage = "idle" | "writing" | "sending" | "sent";

export function Feedback({
  sessionId,
  turn,
  initial = null,
}: {
  sessionId: string;
  turn: number;
  /** The rating already given (a reopened conversation). */
  initial?: Rating | null;
}) {
  const api = useApi();
  const [rating, setRating] = useState<Rating | null>(initial);
  const [stage, setStage] = useState<Stage>(initial ? "sent" : "idle");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);

  const send = async (chosen: Rating, correction = "") => {
    setStage("sending");
    setError(null);
    try {
      await api.postJson("sessions", subPath(sessionId, "turns", String(turn), "feedback"), feedbackRequest(chosen, correction));
      setRating(chosen);
      setStage("sent");
    } catch (failure) {
      setError(errorText(failure) ?? "The feedback couldn't be sent.");
      setStage(chosen === "down" ? "writing" : "idle");
    }
  };

  const thumb = (value: Rating) => {
    const Icon = value === "up" ? ThumbsUp : ThumbsDown;
    const label = value === "up" ? "Good answer" : "Bad answer";
    return (
      <button
        type="button"
        aria-label={label}
        title={label}
        aria-pressed={rating === value}
        disabled={stage === "sending"}
        onClick={() => {
          if (value === "up") void send("up");
          else {
            setStage("writing");
            setError(null);
          }
        }}
        className={cx(
          "rounded-md p-1.5 hover:bg-surface-muted disabled:opacity-50",
          rating === value ? "text-accent" : "text-subtle hover:text-fg",
        )}
      >
        <Icon aria-hidden className="size-4" />
      </button>
    );
  };

  return (
    <div className="space-y-2" role="group" aria-label="Feedback on this answer">
      <div className="flex items-center gap-1 text-xs text-subtle">
        <span className="mr-1">Was this helpful?</span>
        {thumb("up")}
        {thumb("down")}
        {stage === "sent" && (
          <span role="status" className="ml-1 flex items-center gap-1 text-success">
            <Check aria-hidden className="size-3.5" /> Thanks for the feedback
          </span>
        )}
      </div>
      {stage === "writing" || (stage === "sending" && rating !== "up") ? (
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            void send("down", note);
          }}
        >
          <label htmlFor={`correction-${sessionId}-${turn}`} className="block text-xs font-medium text-muted">
            What should the answer have been? <span className="font-normal text-subtle">(optional)</span>
          </label>
          <textarea
            id={`correction-${sessionId}-${turn}`}
            value={note}
            onChange={(event) => setNote(event.target.value)}
            rows={2}
            placeholder="e.g. it should count trips, not shipments"
            className="w-full resize-y rounded-md border border-border-strong bg-surface px-2 py-1.5 text-sm text-fg placeholder:text-subtle focus:outline-none focus-visible:ring-2 focus-visible:ring-accent"
          />
          <div className="flex gap-2">
            <Button size="sm" variant="primary" type="submit" disabled={stage === "sending"}>
              Send feedback
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setStage(rating ? "sent" : "idle");
                setError(null);
              }}
            >
              Cancel
            </Button>
          </div>
        </form>
      ) : null}
      {error && (
        <p role="alert" className="text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
