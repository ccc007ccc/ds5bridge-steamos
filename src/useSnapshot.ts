import { addEventListener, call, removeEventListener } from "@decky/api";
import { useCallback, useEffect, useState } from "react";

import type { Snapshot } from "./types";

type Route = "start_local_build" | "load_modules" | "delete_modules";
export type RuntimeMethod =
  | "settings.reset"
  | "input.poll"
  | "audio.set"
  | "controller.tuning"
  | "controller.idle_disconnect"
  | "audio.buffer"
  | "audio.pace"
  | "audio.trim"
  | "audio.test";

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function useSnapshot() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const value = await call<[], Snapshot>("get_snapshot");
      setSnapshot(value);
      setRequestError(null);
    } catch (error) {
      setRequestError(errorMessage(error));
    }
  }, []);

  useEffect(() => {
    let active = true;
    const onState = (value: Snapshot) => {
      if (active) setSnapshot(value);
    };
    addEventListener<[Snapshot]>("state_changed", onState);
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
      removeEventListener("state_changed", onState);
    };
  }, [refresh]);

  const invoke = useCallback(async (route: Route) => {
    setPending(true);
    setRequestError(null);
    try {
      const value = await call<[], Snapshot>(route);
      setSnapshot(value);
    } catch (error) {
      setRequestError(errorMessage(error));
      await refresh();
    } finally {
      setPending(false);
    }
  }, [refresh]);

  const setEnabled = useCallback(async (enabled: boolean) => {
    setPending(true);
    setRequestError(null);
    try {
      const value = await call<[boolean], Snapshot>("set_enabled", enabled);
      setSnapshot(value);
    } catch (error) {
      setRequestError(errorMessage(error));
      await refresh();
    } finally {
      setPending(false);
    }
  }, [refresh]);

  const control = useCallback(async (method: RuntimeMethod, params: Record<string, unknown>) => {
    setPending(true);
    setRequestError(null);
    try {
      const value = await call<[RuntimeMethod, Record<string, unknown>], Snapshot>(
        "runtime_control",
        method,
        params,
      );
      setSnapshot(value);
    } catch (error) {
      setRequestError(errorMessage(error));
      await refresh();
    } finally {
      setPending(false);
    }
  }, [refresh]);

  return { snapshot, requestError, pending, invoke, setEnabled, control, refresh };
}
