"use client";

import { useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Loader2,
  Mic,
  Pause,
  Play,
  Users,
  UserRound,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";

import { api } from "@/lib/api";
import type { VoiceCastLine, VoiceCastSpeaker } from "@/lib/types";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { Button } from "@/components/ui/button";
import { VoiceLibraryModal, getVoiceById } from "@/components/outsee/voice-library-modal";
import { cn } from "@/lib/utils";
import { useT } from "@/i18n/provider";

function EmotionBadge({ emotion }: { emotion: string }) {
  const t = useT("studio-extra");
  if (!emotion.trim()) return null;
  return (
    <span
      className="shrink-0 rounded-full border border-fuchsia-500/25 bg-fuchsia-500/10 px-2 py-0.5 text-[10px] text-fuchsia-200"
      title={t("Эмоция, записанная в данных сцены")}
    >
      {emotion}
    </span>
  );
}

function SpeakerCard({
  speaker,
  draft,
  onPickVoice,
  onApprove,
  onRevoke,
  saving,
}: {
  speaker: VoiceCastSpeaker;
  draft: string;
  onPickVoice: () => void;
  onApprove: () => void;
  onRevoke: () => void;
  saving: boolean;
}) {
  const t = useT("studio-extra");
  const ruVoice = getVoiceById(draft || speaker.voice_id);
  const [isPlaying, setIsPlaying] = useState(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const voiceName = ruVoice?.name || speaker.voice_name || draft || t("не выбран");

  const toggleSample = () => {
    const voiceId = draft || speaker.voice_id;
    if (!voiceId) return;
    if (isPlaying) {
      audioRef.current?.pause();
      audioRef.current = null;
      setIsPlaying(false);
      return;
    }
    const url = ruVoice?.sample_url || `/api/voices/${voiceId}/sample`;
    const audio = new Audio(url);
    audioRef.current = audio;
    setIsPlaying(true);
    audio.play().catch(() => setIsPlaying(false));
    audio.onended = () => {
      setIsPlaying(false);
      audioRef.current = null;
    };
    audio.onerror = () => {
      setIsPlaying(false);
      audioRef.current = null;
    };
  };

  return (
    <div
      className={cn(
        "flex flex-col gap-3 rounded-lg border p-3",
        speaker.approved
          ? "border-emerald-500/30 bg-emerald-500/[0.05]"
          : "border-white/10 bg-white/[0.02]",
      )}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 items-start gap-3">
          {speaker.image_url ? (
            <a
              href={speaker.image_url.replace("?thumb=1", "")}
              target="_blank"
              rel="noreferrer"
              className="block shrink-0 overflow-hidden rounded-lg border border-white/15 bg-black/30"
              title={t("{name} — открыть референс", { name: speaker.name })}
            >
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={speaker.image_url}
                alt={speaker.name}
                loading="lazy"
                className="block h-32 w-auto"
              />
            </a>
          ) : (
            <span className="flex h-32 w-20 shrink-0 items-center justify-center rounded-lg border border-white/10 bg-black/30 text-white/25">
              <UserRound className="h-8 w-8" />
            </span>
          )}
          <div className="flex min-w-0 flex-col gap-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="truncate text-sm font-semibold text-foreground">{speaker.name}</span>
              <span className="rounded border border-white/15 bg-white/[0.04] px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                {speaker.code}
              </span>
              <span className="text-[11px] text-muted-foreground">
                {speaker.lines_count} {t(speaker.lines_count === 1 ? "реплика" : "реплик")}
              </span>
            </div>
            {speaker.emotions.length > 0 ? (
              <div className="flex flex-wrap items-center gap-1">
                {speaker.emotions.map((emotion) => (
                  <EmotionBadge key={emotion} emotion={emotion} />
                ))}
              </div>
            ) : null}
          </div>
        </div>
        <span
          className={cn(
            "shrink-0 rounded border px-1.5 py-0.5 text-[10px]",
            speaker.approved
              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
              : "border-amber-500/40 bg-amber-500/10 text-amber-300",
          )}
        >
          {speaker.approved ? t("голос утверждён") : t("не утверждён")}
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="flex min-w-0 flex-1 items-center gap-2 rounded-md border border-white/10 bg-black/25 px-2 py-1.5">
          <Mic className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
          <span className="min-w-0 truncate text-[12px] text-white/85">{voiceName}</span>
          {draft || speaker.voice_id ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={toggleSample}
              className="ml-auto h-7 shrink-0 gap-1 px-2 text-[11px]"
            >
              {isPlaying ? <Pause className="h-3 w-3" /> : <Play className="h-3 w-3 text-cyan-400" />}
              {isPlaying ? t("Пауза") : t("Образец")}
            </Button>
          ) : null}
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={onPickVoice}
          className="h-8 gap-1.5 border-cyan-500/30 text-xs text-cyan-400 hover:bg-cyan-500/10 hover:text-cyan-300"
        >
          <Mic className="h-3.5 w-3.5" />
          {t("Библиотека 200 голосов")}
        </Button>
        {speaker.approved ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={saving}
            onClick={onRevoke}
            className="h-8 gap-1.5 text-xs text-muted-foreground hover:text-foreground"
          >
            <XCircle className="h-3.5 w-3.5" />
            {t("Снять")}
          </Button>
        ) : (
          <Button
            type="button"
            size="sm"
            disabled={saving || !(draft || speaker.voice_id)}
            onClick={onApprove}
            className="h-8 gap-1.5 text-xs"
          >
            <CheckCircle2 className="h-3.5 w-3.5" />
            {t("Утвердить")}
          </Button>
        )}
        {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" /> : null}
      </div>
    </div>
  );
}

function SceneLines({
  frameNumber,
  lines,
  speakers,
}: {
  frameNumber: number;
  lines: VoiceCastLine[];
  speakers: VoiceCastSpeaker[];
}) {
  const t = useT("studio-extra");
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-md border border-white/5 bg-black/20">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 px-2 py-1.5 text-left text-[11px] text-muted-foreground hover:text-foreground"
      >
        {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
        <span className="font-medium text-foreground">{t("Сцена {n}", { n: frameNumber })}</span>
        <span>· {t("{n} репл.", { n: lines.length })}</span>
        <span className="ml-auto flex flex-wrap gap-1">
          {Array.from(new Set(lines.map((l) => l.emotion).filter(Boolean))).map((emotion) => (
            <EmotionBadge key={emotion} emotion={emotion} />
          ))}
        </span>
      </button>
      {open ? (
        <div className="flex flex-col gap-1.5 border-t border-white/5 px-2 py-2">
          {lines.map((line) => {
            const speaker = speakers.find((s) => s.code === line.speaker);
            return (
              <div key={`${line.frame_number}-${line.order}`} className="flex items-start gap-2 text-[11px]">
                <span className="w-28 shrink-0 truncate text-cyan-300" title={line.speaker}>
                  {speaker?.name || line.speaker}
                </span>
                <EmotionBadge emotion={line.emotion} />
                <span className="min-w-0 flex-1 text-white/80">{line.text}</span>
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

export function VoiceCastPanel({ projectId }: { projectId: number }) {
  const t = useT("studio-extra");
  const qc = useQueryClient();
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [linesOpen, setLinesOpen] = useState(false);
  const [libraryFor, setLibraryFor] = useState<string | null>(null);

  const cast = useQuery({
    queryKey: ["voice-cast", projectId],
    queryFn: () => api.getVoiceCast(projectId),
    enabled: projectId > 0,
  });

  const data = cast.data;

  const save = useMutation({
    mutationFn: (payload: {
      code: string;
      voice_id: string;
      voice_name?: string;
      approved: boolean | null;
    }) =>
      api.putVoiceCast(projectId, {
        [payload.code]: {
          voice_id: payload.voice_id,
          voice_name: payload.voice_name,
          approved: payload.approved,
        },
      }),
    onSuccess: (payload, variables) => {
      if (payload.status.ready) {
        toast.success(t("Все голоса утверждены — можно запускать ноду «Озвучка»"));
      } else if (variables.approved) {
        toast.success(t("Голос утверждён"));
      } else if (variables.approved === false) {
        toast.success(t("Утверждение снято"));
      } else {
        toast.success(t("Голос выбран"));
      }
      qc.invalidateQueries({ queryKey: ["voice-cast", projectId] });
      qc.invalidateQueries({ queryKey: ["project", projectId] });
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const savingFor = save.isPending ? save.variables?.code ?? "" : "";

  const linesByFrame = useMemo(() => {
    const map = new Map<number, VoiceCastLine[]>();
    for (const line of data?.lines ?? []) {
      const bucket = map.get(line.frame_number) ?? [];
      bucket.push(line);
      map.set(line.frame_number, bucket);
    }
    return Array.from(map.entries());
  }, [data]);

  if (cast.isLoading) {
    return (
      <section className="flex items-center gap-2 rounded-lg border border-white/10 bg-white/[0.02] p-4 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" />
        {t("Читаю реплики и персонажей…")}
      </section>
    );
  }

  if (cast.isError) {
    return (
      <section className="rounded-lg border border-red-500/30 bg-red-500/[0.05] p-4 text-sm text-red-300">
        {t("Не удалось загрузить персонажей: {error}", { error: errorMessageFromUnknown(cast.error) })}
      </section>
    );
  }

  if (!data || data.speakers.length === 0) {
    return (
      <section className="rounded-lg border border-white/10 bg-white/[0.02] p-4">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-foreground">
          <Users className="h-4 w-4 text-cyan-400" />
          {t("Реплики по персонажам")}
        </h3>
        <p className="mt-1 text-xs text-muted-foreground">
          {t("В сценах проекта пока нет речи. Шаг «Озвучка» озвучит обычный закадровый текст.")}
        </p>
      </section>
    );
  }

  const status = data.status;
  const librarySpeaker = libraryFor
    ? data.speakers.find((s) => s.code === libraryFor) ?? null
    : null;

  return (
    <section className="flex flex-col gap-4 rounded-lg border border-white/10 bg-white/[0.02] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold text-foreground">
            <Users className="h-4 w-4 text-cyan-400" />
            {t("Реплики по персонажам")}
          </h3>
          <p className="mt-1 text-xs text-muted-foreground">
            {t("{frames} сцен с речью · {lines} реплик · {speakers} персонажей", {
              frames: data.frames_with_speech,
              lines: data.lines_total,
              speakers: data.speakers.length,
            })}
          </p>
        </div>
        <span
          className={cn(
            "rounded border px-2 py-1 text-[11px]",
            status.ready
              ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
              : "border-amber-500/40 bg-amber-500/10 text-amber-300",
          )}
        >
          {status.ready
            ? t("Все голоса утверждены")
            : t("Утверждено {approved} из {total}", { approved: status.approved, total: status.total })}
        </span>
      </div>

      {!status.ready ? (
        <p className="rounded-md border border-amber-500/25 bg-amber-500/[0.06] px-3 py-2 text-[11px] text-amber-200">
          {t("Пока голоса не утверждены у всех говорящих, шаг «Озвучка» не стартует: иначе реплики озвучились бы голосом проекта.")}
        </p>
      ) : null}

      <div className="flex flex-col gap-3">
        {data.speakers.map((speaker) => (
          <SpeakerCard
            key={speaker.code}
            speaker={speaker}
            draft={drafts[speaker.code] ?? speaker.voice_id ?? ""}
            saving={savingFor === speaker.code}
            onPickVoice={() => setLibraryFor(speaker.code)}
            onApprove={() => {
              const voiceId = drafts[speaker.code] ?? speaker.voice_id;
              const voice = getVoiceById(voiceId);
              save.mutate({
                code: speaker.code,
                voice_id: voiceId,
                voice_name: voice?.name || speaker.voice_name,
                approved: true,
              });
            }}
            onRevoke={() =>
              save.mutate({
                code: speaker.code,
                voice_id: drafts[speaker.code] ?? speaker.voice_id,
                voice_name: speaker.voice_name,
                approved: false,
              })
            }
          />
        ))}
      </div>

      <div className="flex flex-col gap-2">
        <button
          type="button"
          onClick={() => setLinesOpen((v) => !v)}
          className="flex w-fit items-center gap-1.5 text-[11px] text-muted-foreground hover:text-foreground"
        >
          {linesOpen ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          {linesOpen ? t("Свернуть реплики") : t("Реплики ({n}) — показать", { n: data.lines_total })}
        </button>
        {linesOpen ? (
          <div className="flex max-h-[340px] flex-col gap-2 overflow-y-auto rounded-md border border-white/5 bg-black/20 p-2">
            {linesByFrame.map(([frameNumber, lines]) => (
              <SceneLines
                key={frameNumber}
                frameNumber={frameNumber}
                lines={lines}
                speakers={data.speakers}
              />
            ))}
          </div>
        ) : null}
      </div>

      {librarySpeaker ? (
        <VoiceLibraryModal
          open={libraryFor != null}
          onOpenChange={(open) => setLibraryFor(open ? librarySpeaker.code : null)}
          selectedVoiceId={drafts[librarySpeaker.code] ?? librarySpeaker.voice_id}
          onSelectVoice={(voiceId, voiceName) => {
            setDrafts((prev) => ({ ...prev, [librarySpeaker.code]: voiceId }));
            save.mutate({
              code: librarySpeaker.code,
              voice_id: voiceId,
              voice_name: voiceName,
              approved: null,
            });
            setLibraryFor(null);
          }}
        />
      ) : null}
    </section>
  );
}
