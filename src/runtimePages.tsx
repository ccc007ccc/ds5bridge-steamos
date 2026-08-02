import {
  DialogBody,
  DialogButton,
  DialogControlsSection,
  DialogControlsSectionHeader,
  DropdownItem,
  Field,
  Focusable,
  SliderField,
  ToggleField,
} from "@decky/ui";
import { useEffect, useRef, useState } from "react";
import type { ComponentProps } from "react";
import { FaPlay, FaStop } from "react-icons/fa";

import {
  audioTestButtonLabel,
  audioTestNeedsStop,
  nextAudioTestMode,
} from "./audioTest";
import type { ActiveAudioTestMode } from "./audioTest";
import type {
  RuntimeAudioStatus,
  Snapshot,
} from "./types";
import type { RuntimeMethod } from "./useSnapshot";

export type Control = (method: RuntimeMethod, params: Record<string, unknown>) => Promise<void>;

export interface RuntimePageProps {
  snapshot: Snapshot;
  busy: boolean;
  control: Control;
  requestError: string | null;
}

const ROUTE_LABELS: Record<string, string> = {
  auto: "自动",
  builtin: "手柄内置",
  headset: "耳机",
  off: "关闭",
};

function Notice({ children }: { children: string }) {
  return (
    <div
      style={{
        background: "rgba(233,180,76,.09)",
        borderLeft: "3px solid #e9b44c",
        borderRadius: "4px",
        marginBottom: "16px",
        padding: "10px 12px",
      }}
    >
      {children}
    </div>
  );
}

export function DeferredSlider({
  value,
  disabled,
  onCommit,
  ...props
}: Omit<ComponentProps<typeof SliderField>, "value" | "disabled" | "onChange"> & {
  value: number;
  disabled: boolean;
  onCommit: (value: number) => void;
}) {
  const [local, setLocal] = useState(value);
  const timer = useRef<number | null>(null);
  useEffect(() => {
    setLocal(value);
  }, [value]);
  useEffect(() => () => {
    if (timer.current !== null) window.clearTimeout(timer.current);
  }, []);
  return (
    <SliderField
      {...props}
      disabled={disabled}
      value={local}
      onChange={(next) => {
        setLocal(next);
        if (timer.current !== null) window.clearTimeout(timer.current);
        timer.current = window.setTimeout(() => onCommit(next), 180);
      }}
    />
  );
}

function RuntimeUnavailable({ snapshot, requestError }: { snapshot: Snapshot; requestError: string | null }) {
  if (requestError) return <Notice>{requestError}</Notice>;
  if (snapshot.integration.state === "running" && snapshot.integration.runtime.status) return null;
  return <Notice>请先在侧栏启用 DS5Bridge；runtime 运行后才能读取和修改这些设置。</Notice>;
}

function TrimSlider({
  label,
  field,
  audio,
  disabled,
  control,
}: {
  label: string;
  field: keyof RuntimeAudioStatus["trim"];
  audio: RuntimeAudioStatus;
  disabled: boolean;
  control: Control;
}) {
  const trim = audio.trim;
  const raw = trim[field];
  if (typeof raw !== "number" || field === "min_mb" || field === "max_mb" || field === "step_mb") return null;
  return (
    <DeferredSlider
      label={label}
      value={raw / 100}
      min={trim.min_mb / 100}
      max={trim.max_mb / 100}
      step={trim.step_mb / 100}
      valueSuffix=" dB"
      showValue
      resetValue={0}
      disabled={disabled}
      onCommit={(value) => void control("audio.trim", { [field]: Math.round(value * 100) })}
    />
  );
}

export function AudioHapticsPage({ snapshot, busy, control, requestError }: RuntimePageProps) {
  const runtime = snapshot.integration.runtime;
  const status = runtime.status;
  const audio = status?.audio;
  const controller = status?.controller;
  const disabled = busy || !audio || snapshot.integration.state !== "running";
  const meter = status?.state === "bridged" && runtime.telemetry
    ? Math.max(0, Math.min(100, runtime.telemetry.mic_level * 100))
    : null;
  const testMode = audio?.test_mode ?? "off";
  const testModeRef = useRef(testMode);
  testModeRef.current = testMode;
  useEffect(() => () => {
    if (audioTestNeedsStop(testModeRef.current)) {
      void control("audio.test", { mode: "stop" });
    }
  }, [control]);
  const setTestMode = (mode: ActiveAudioTestMode) => {
    void control("audio.test", { mode: nextAudioTestMode(testMode, mode) });
  };
  const testButtonContent = (mode: ActiveAudioTestMode) => (
    <span style={{ alignItems: "center", display: "inline-flex", gap: "8px", justifyContent: "center" }}>
      {testMode === mode ? <FaStop aria-hidden="true" /> : <FaPlay aria-hidden="true" />}
      <span>{audioTestButtonLabel(testMode, mode)}</span>
    </span>
  );
  return (
    <DialogBody>
      <RuntimeUnavailable requestError={requestError} snapshot={snapshot} />
      {controller ? (
        <DialogControlsSection>
          <DialogControlsSectionHeader>反馈强度</DialogControlsSectionHeader>
          <DeferredSlider
            label="普通震动调整"
            value={controller.rumble_intensity_adjustment}
            min={controller.intensity_adjustment_min}
            max={controller.intensity_adjustment_max}
            step={controller.intensity_adjustment_step}
            valueSuffix="%"
            showValue
            resetValue={0}
            disabled={disabled}
            onCommit={(value) => void control("controller.tuning", { rumble_intensity_adjustment: value })}
          />
          <DeferredSlider
            label="HD 触觉调整"
            value={controller.haptics_intensity_adjustment}
            min={controller.intensity_adjustment_min}
            max={controller.intensity_adjustment_max}
            step={controller.intensity_adjustment_step}
            valueSuffix="%"
            showValue
            resetValue={0}
            disabled={disabled}
            onCommit={(value) => void control("controller.tuning", { haptics_intensity_adjustment: value })}
          />
          <DeferredSlider
            label="自适应扳机调整"
            value={controller.trigger_intensity_adjustment}
            min={controller.intensity_adjustment_min}
            max={controller.intensity_adjustment_max}
            step={controller.intensity_adjustment_step}
            valueSuffix="%"
            showValue
            resetValue={0}
            disabled={disabled}
            onCommit={(value) => void control("controller.tuning", { trigger_intensity_adjustment: value })}
          />
        </DialogControlsSection>
      ) : null}
      <DialogControlsSection>
        <DialogControlsSectionHeader>声音与触觉</DialogControlsSectionHeader>
        <DropdownItem
          label="可听声音输出"
          disabled={disabled}
          rgOptions={(audio?.output_route_choices ?? ["auto", "builtin", "headset", "off"]).map((route) => ({
            data: route,
            label: ROUTE_LABELS[route],
          }))}
          selectedOption={audio?.output_route ?? "auto"}
          onChange={(option) => void control("audio.set", { output_route: option.data })}
        />
        <ToggleField
          label="HD 触觉音频"
          checked={audio?.haptics ?? false}
          disabled={disabled}
          onChange={(checked) => void control("audio.set", { haptics: checked })}
        />
        {audio ? (
          <>
            <DeferredSlider
              label="扬声器增益"
              value={audio.trim.speaker_mb / 100}
              min={audio.trim.min_mb / 100}
              max={audio.trim.max_mb / 100}
              step={audio.trim.step_mb / 100}
              valueSuffix=" dB"
              showValue
              resetValue={0}
              disabled={disabled}
              onCommit={(value) => void control("audio.trim", { speaker_mb: Math.round(value * 100) })}
            />
            <DeferredSlider
              label="音频缓冲"
              value={audio.buffer_len}
              min={audio.buffer_len_min}
              max={audio.buffer_len_max}
              step={1}
              valueSuffix=" 报告"
              showValue
              disabled={disabled}
              onCommit={(value) => void control("audio.buffer", { len: value })}
            />
            <DeferredSlider
              label="发送间隔"
              value={audio.interval_us}
              min={audio.interval_us_min}
              max={audio.interval_us_max}
              step={100}
              valueSuffix=" μs"
              showValue
              disabled={disabled}
              onCommit={(value) => void control("audio.pace", { interval_us: value })}
            />
            <Focusable style={{ display: "flex", flexWrap: "wrap", gap: "12px", paddingTop: "8px" }}>
              <DialogButton
                disabled={disabled || status?.state !== "bridged"}
                onClick={() => setTestMode("speaker")}
                style={{ minWidth: "220px" }}
              >
                {testButtonContent("speaker")}
              </DialogButton>
              <DialogButton
                disabled={disabled || status?.state !== "bridged"}
                onClick={() => setTestMode("haptics")}
                style={{ minWidth: "220px" }}
              >
                {testButtonContent("haptics")}
              </DialogButton>
            </Focusable>
          </>
        ) : null}
      </DialogControlsSection>
      <DialogControlsSection>
        <DialogControlsSectionHeader>麦克风</DialogControlsSectionHeader>
        <ToggleField
          label="允许手柄麦克风"
          checked={audio?.mic ?? false}
          disabled={disabled}
          onChange={(checked) => void control("audio.set", { mic: checked })}
        />
        <DropdownItem
          label="麦克风来源"
          disabled={disabled || !audio?.mic}
          rgOptions={(audio?.microphone_source_choices ?? ["auto", "builtin", "headset", "off"]).map((source) => ({
            data: source,
            label: ROUTE_LABELS[source],
          }))}
          selectedOption={audio?.microphone_source ?? "auto"}
          onChange={(option) => void control("audio.set", { microphone_source: option.data })}
        />
        <Field label="实时电平">{meter === null ? "暂无数据" : `${meter.toFixed(1)}%`}</Field>
        {runtime.telemetry && status?.state === "bridged" ? (
          <Field label="最近解码帧">{runtime.telemetry.mic_decoded}</Field>
        ) : null}
      </DialogControlsSection>
      {audio ? (
        <DialogControlsSection>
          <DialogControlsSectionHeader>声道校准</DialogControlsSectionHeader>
          <TrimSlider label="扬声器左声道" field="speaker_left_mb" audio={audio} disabled={disabled} control={control} />
          <TrimSlider label="扬声器右声道" field="speaker_right_mb" audio={audio} disabled={disabled} control={control} />
          <TrimSlider label="触觉左声道" field="haptics_left_mb" audio={audio} disabled={disabled} control={control} />
          <TrimSlider label="触觉右声道" field="haptics_right_mb" audio={audio} disabled={disabled} control={control} />
          <TrimSlider label="麦克风" field="microphone_mb" audio={audio} disabled={disabled} control={control} />
        </DialogControlsSection>
      ) : null}
      <DialogControlsSection>
        <DialogControlsSectionHeader>重置</DialogControlsSectionHeader>
        <Focusable style={{ display: "flex", flexWrap: "wrap", gap: "12px" }}>
          <DialogButton disabled={disabled} onClick={() => void control("settings.reset", { scope: "audio" })}>
            恢复音频默认值
          </DialogButton>
        </Focusable>
      </DialogControlsSection>
    </DialogBody>
  );
}
