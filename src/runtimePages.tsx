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

import type {
  RuntimeAudioStatus,
  RuntimeStatus,
  RuntimeTelemetry,
  Snapshot,
} from "./types";
import type { RuntimeMethod } from "./useSnapshot";

type Control = (method: RuntimeMethod, params: Record<string, unknown>) => Promise<void>;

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

function statusLabel(status: RuntimeStatus | null): string {
  switch (status?.state) {
    case "no_controller": return "等待蓝牙 DualSense";
    case "available": return "手柄已连接，等待桥接";
    case "bridged": return "正在桥接";
    case "blocked": return "桥接被阻止";
    default: return "暂无运行数据";
  }
}

function linkLabel(telemetry: RuntimeTelemetry | null): string {
  switch (telemetry?.link) {
    case "good": return "良好";
    case "fair": return "一般";
    case "poor": return "较差";
    default: return "暂无数据";
  }
}

function DeferredSlider({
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

export function ControllerPage({ snapshot, busy, control, requestError }: RuntimePageProps) {
  const runtime = snapshot.integration.runtime;
  const status = runtime.status;
  const telemetry = runtime.telemetry;
  const disabled = busy || !status || snapshot.integration.state !== "running";
  const controller = status?.controller;
  return (
    <DialogBody>
      <RuntimeUnavailable requestError={requestError} snapshot={snapshot} />
      <DialogControlsSection>
        <DialogControlsSectionHeader>手柄状态</DialogControlsSectionHeader>
        <Field label="桥接状态">{statusLabel(status)}</Field>
        {status?.real_mac ? <Field label="实体地址">{status.real_mac}</Field> : null}
        {status?.virtual_mac ? <Field label="虚拟地址">{status.virtual_mac}</Field> : null}
        {status?.reason ? <Field label="阻止原因">{status.reason}</Field> : null}
        {status?.state === "bridged" && telemetry ? (
          <>
            <Field label="输入采样率">{telemetry.rate_hz > 0 ? `${telemetry.rate_hz.toFixed(1)} Hz` : "正在采样"}</Field>
            <Field label="蓝牙链路">{linkLabel(telemetry)}</Field>
            <Field label="停顿">{`${telemetry.stalls_per_second.toFixed(1)} 次/秒`}</Field>
          </>
        ) : null}
      </DialogControlsSection>
      <DialogControlsSection>
        <DialogControlsSectionHeader>输入与反馈</DialogControlsSectionHeader>
        <DropdownItem
          label="USB 输入轮询"
          description="实时模式延迟最低；固定模式便于兼容或诊断。"
          disabled={disabled}
          rgOptions={(status?.input.poll_mode_choices ?? ["250", "500", "realtime"]).map((mode) => ({
            data: mode,
            label: mode === "realtime" ? "实时" : `${mode} Hz`,
          }))}
          selectedOption={status?.input.poll_mode ?? "realtime"}
          onChange={(option) => void control("input.poll", { mode: option.data })}
        />
        {controller ? (
          <>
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
            <DeferredSlider
              label="无操作自动断开"
              value={controller.idle_disconnect_minutes}
              min={controller.idle_disconnect_min_minutes}
              max={controller.idle_disconnect_max_minutes}
              step={controller.idle_disconnect_step_minutes}
              valueSuffix=" 分钟"
              showValue
              resetValue={0}
              disabled={disabled}
              onCommit={(value) => void control("controller.idle_disconnect", { minutes: value })}
            />
          </>
        ) : null}
        <DialogButton disabled={disabled} onClick={() => void control("settings.reset", { scope: "input" })}>
          恢复输入默认值
        </DialogButton>
      </DialogControlsSection>
    </DialogBody>
  );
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

export function AudioPage({ snapshot, busy, control, requestError }: RuntimePageProps) {
  const status = snapshot.integration.runtime.status;
  const audio = status?.audio;
  const disabled = busy || !audio || snapshot.integration.state !== "running";
  return (
    <DialogBody>
      <RuntimeUnavailable requestError={requestError} snapshot={snapshot} />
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
              label="手柄扬声器硬件增益"
              value={audio.speaker_hardware_gain}
              min={0}
              max={audio.speaker_hardware_gain_max}
              step={1}
              showValue
              resetValue={0}
              disabled={disabled}
              onCommit={(value) => void control("controller.tuning", { speaker_hardware_gain: value })}
            />
            <DeferredSlider
              label="音频队列"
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
          </>
        ) : null}
      </DialogControlsSection>
      {audio ? (
        <DialogControlsSection>
          <DialogControlsSectionHeader>声道校准</DialogControlsSectionHeader>
          <TrimSlider label="扬声器左声道" field="speaker_left_mb" audio={audio} disabled={disabled} control={control} />
          <TrimSlider label="扬声器右声道" field="speaker_right_mb" audio={audio} disabled={disabled} control={control} />
          <TrimSlider label="触觉左声道" field="haptics_left_mb" audio={audio} disabled={disabled} control={control} />
          <TrimSlider label="触觉右声道" field="haptics_right_mb" audio={audio} disabled={disabled} control={control} />
        </DialogControlsSection>
      ) : null}
      <DialogControlsSection>
        <DialogControlsSectionHeader>测试与重置</DialogControlsSectionHeader>
        <Focusable style={{ display: "flex", flexWrap: "wrap", gap: "12px" }}>
          <DialogButton disabled={disabled || status?.state !== "bridged"} onClick={() => void control("audio.test", { tone: true, tone_ms: 3000 })}>
            播放提示音
          </DialogButton>
          <DialogButton disabled={disabled || status?.state !== "bridged"} onClick={() => void control("audio.test", { tone: true, tone_ms: 3000, rumble: true, rumble_ms: 1000 })}>
            提示音与震动
          </DialogButton>
          <DialogButton disabled={disabled} onClick={() => void control("settings.reset", { scope: "audio" })}>
            恢复音频默认值
          </DialogButton>
        </Focusable>
      </DialogControlsSection>
    </DialogBody>
  );
}

export function MicrophonePage({ snapshot, busy, control, requestError }: RuntimePageProps) {
  const runtime = snapshot.integration.runtime;
  const audio = runtime.status?.audio;
  const disabled = busy || !audio || snapshot.integration.state !== "running";
  const meter = runtime.status?.state === "bridged" && runtime.telemetry
    ? Math.max(0, Math.min(100, runtime.telemetry.mic_level * 100))
    : null;
  return (
    <DialogBody>
      <RuntimeUnavailable requestError={requestError} snapshot={snapshot} />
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
        {audio ? (
          <TrimSlider label="麦克风校准" field="microphone_mb" audio={audio} disabled={disabled} control={control} />
        ) : null}
        <Field label="实时电平">{meter === null ? "暂无数据" : `${meter.toFixed(1)}%`}</Field>
        {runtime.telemetry && runtime.status?.state === "bridged" ? (
          <Field label="最近解码帧">{runtime.telemetry.mic_decoded}</Field>
        ) : null}
      </DialogControlsSection>
    </DialogBody>
  );
}
