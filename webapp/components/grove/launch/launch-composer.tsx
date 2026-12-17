"use client";

import { useRef } from "react";
import { SlidersHorizontalIcon } from "lucide-react";

import {
  Composer,
  ComposerActions,
  ComposerBar,
  ComposerSend,
  ComposerToolbar,
} from "@/components/elements/composer";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useCreateWorkspaceUi } from "@/components/grove/fleet/create-store";
import { useHeightTween } from "@/components/grove/dictation-waveform";
import { LaunchAttachFiles, LaunchAttachmentChips } from "./composer-files";
import { useOpenPillKind } from "./control-pill";
import { LaunchControlRow } from "./controls/control-row";
import { ModelPill } from "./controls/model-pill";
import { LaunchDictateButton, LaunchVoiceView } from "./launch-dictation";
import { useLaunchDraft } from "./launch-draft";
import { LAUNCH_TESTIDS, useLaunchControls } from "./launch-state";
import { LaunchSummary } from "./launch-summary";
import { LaunchTip } from "./launch-tip";
import { customModelError } from "@/lib/grove/adapters/launch";

/**
 * The task brief on the vendored `elements/composer` anatomy: attach, model and
 * effort left, dictate and send right, with the configuration shelf (and the
 * expand control) connected directly beneath. No assistant-ui runtime is
 * mounted on this route (see `useLaunchSubmit`), so plain state drives it.
 * While dictating, the voice view replaces both editor and toolbar; the draft
 * and staged files live above and are untouched.
 */
export function LaunchComposer({
  disabled,
  expanded,
  inputRef,
  expandControl,
  noteTestIds,
}: {
  readonly disabled: boolean;
  readonly expanded: boolean;
  readonly inputRef: React.RefObject<HTMLTextAreaElement | null>;
  readonly expandControl: React.ReactNode;
  /** The moved dialog retains its established error/refusal selectors on this one note. */
  readonly noteTestIds?: { readonly error: string; readonly refusal: string };
}): React.ReactNode {
  const { values } = useLaunchControls();
  const openMoreOptions = useCreateWorkspaceUi((state) => state.setOpen);
  const { launch, dictation } = useLaunchDraft();
  const openKind = useOpenPillKind();
  // The pill collapse between the editor and the recording strip, and back.
  const bar = useRef<HTMLDivElement | null>(null);
  useHeightTween(bar, dictation.phase === "idle" ? "text" : "voice");
  const voice = dictation.available && dictation.phase !== "idle" ? dictation.phase : null;
  const customModelInvalid =
    values.customModel && customModelError(values.model ?? "") !== null;
  const blocked = !launch.canSubmit || customModelInvalid;

  return (
    <Composer
      className={expanded ? "flex min-h-0 max-w-none flex-1 flex-col" : "flex max-w-none flex-col"}
      data-testid={LAUNCH_TESTIDS.composer}
    >
      <ComposerBar ref={bar} className={expanded ? "min-h-0 flex-1" : undefined}>
        <LaunchAttachmentChips
          files={launch.attachments}
          onRemove={launch.removeFile}
          onReplace={(index, file) => void launch.replaceFile(index, file)}
        />
        {voice ? (
          <LaunchVoiceView
            phase={voice}
            level={dictation.level}
            onCancel={dictation.cancel}
            onDone={() => void dictation.done()}
            onSend={dictation.send}
          />
        ) : (
          <>
            {expandControl ? (
              <div className="absolute end-2.5 top-2.5 z-10 [&_button]:size-6 [&_button]:rounded-full [&_button_svg]:size-[0.7rem]">
                {expandControl}
              </div>
            ) : null}
            <Textarea
              ref={inputRef}
              value={launch.prompt}
              onChange={(event) => launch.setPrompt(event.target.value)}
              onPaste={(event) => {
                const files = Array.from(event.clipboardData.files);
                if (disabled || files.length === 0) return;
                event.preventDefault();
                void launch.addFiles(files);
              }}
              onKeyDown={(event) => {
                // `isComposing`: Enter in an IME candidate window commits a character.
                if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
                event.preventDefault();
                launch.submit();
              }}
              placeholder="Describe the work you want to do..."
              rows={1}
              className={
                expanded
                  ? "min-h-0 w-full flex-1 resize-none px-3"
                  : "max-h-40 min-h-14 w-full resize-none overflow-y-auto ps-3 pe-9"
              }
              autoFocus
              disabled={disabled}
              enterKeyHint="send"
              aria-label="Task brief"
              data-testid={LAUNCH_TESTIDS.input}
            />
            <ComposerToolbar>
              <ComposerActions className="min-w-0">
                <LaunchTip label="Attach files">
                  <LaunchAttachFiles onAdd={launch.addFiles} disabled={disabled} />
                </LaunchTip>
                <LaunchTip label="Agent and model" suppressed={openKind === "model"}>
                  <ModelPill />
                </LaunchTip>
              </ComposerActions>
              <ComposerActions>
                <LaunchDictateButton available={dictation.available} onStart={dictation.start} />
                <LaunchTip label={launch.isPending ? "Creating workspace" : "Send"}>
                  <ComposerSend
                    streaming={false}
                    aria-label={launch.isPending ? "Creating workspace" : "Send message"}
                    aria-busy={launch.isPending}
                    idle={blocked}
                    disabled={blocked}
                    onClick={launch.submit}
                  />
                </LaunchTip>
              </ComposerActions>
            </ComposerToolbar>
          </>
        )}
      </ComposerBar>
      <ComposerToolbar className="composer-shelf">
        <LaunchControlRow />
        {expanded ? null : (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => openMoreOptions(true)}
            data-slot="composer-shelf-action"
            data-testid="launch-more-options"
          >
            <SlidersHorizontalIcon aria-hidden />
            More options
          </Button>
        )}
      </ComposerToolbar>
      <LaunchSummary testIds={noteTestIds} />
    </Composer>
  );
}
