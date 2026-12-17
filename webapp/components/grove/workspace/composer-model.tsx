"use client";

import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";

import { ChevronDownIcon } from "lucide-react";

import {
  ModelSelector,
  modelSelectorTriggerVariants,
  type ModelOption,
} from "@/components/assistant-ui/model-selector";
import { MODEL_MENU_ROW, ModelMenuCurrent, ModelMenuRowText, ModelMenuRule } from "@/components/grove/model-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { ComposerEffort } from "./composer-effort";
import {
  ModelMark,
  ModelPickerMenu,
  ModelRowBody,
  enrichedCatalog,
  modelOptions,
  modelRows,
  useModelPickerPrefs,
  type ScoredModelOption,
} from "@/components/grove/model-option";
import { modelLabel } from "@/lib/grove/adapters/model";
import { ControlTip } from "./composer-tip";
import {
  useModels,
  useSessionControls,
  useSwitchModel,
  useWorkspace,
  useWorkspaceRepo,
} from "@/lib/grove/hooks";

type RequestedModel = {
  id: string;
  reportedModel: string | null;
};

/**
 * The running session's model control, composed into the workspace composer.
 *
 * ONE trigger opens a short menu: the current model, the effort row and "More
 * models", each of the last two opening its list beside the menu.
 *
 * `models` is the agent's switch vocabulary while `current_model` is a provider
 * report from the transcript, so only an exact catalog match selects a row.
 * Otherwise a delivered request is the choice the reader made in this menu,
 * and it stays pending only until the provider reports a changed model value.
 */
export function ComposerModel({
  workspaceId,
}: {
  readonly workspaceId: string;
}): React.ReactNode {
  const [open, setOpen] = useState(false);
  const [listOpen, setListOpen] = useState(false);
  const [requested, setRequested] = useState<RequestedModel | null>(null);
  const [requestedEffort, setRequestedEffort] = useState<string | null>(null);
  const controls = useSessionControls(workspaceId);
  const switchModel = useSwitchModel(workspaceId);
  const currentModel = controls.data?.current_model ?? null;
  const ids = controls.data?.models ?? [];
  // MEMBERSHIP stays the live session's own switch vocabulary; the catalog
  // supplies only the name and window per row. Swapping the list for the
  // catalog's would offer the agent a model it cannot switch to, and drop one
  // it can — the two answer different questions about the same ids.
  const workspace = useWorkspace(workspaceId);
  const catalog = useModels(
    useWorkspaceRepo(workspace.data),
    workspace.data?.agent_name ?? null,
  );
  const entries = useMemo(
    () => enrichedCatalog(ids, catalog.data),
    [ids, catalog.data],
  );
  const { namespace, options } = useMemo(() => modelOptions(entries), [entries]);
  // A delivery in flight disables every row rather than the control, so the
  // menu still reads while it cannot act.
  const models = useMemo<readonly ScoredModelOption[]>(
    () => options.map((option) => ({ ...option, disabled: switchModel.isPending })),
    [options, switchModel.isPending],
  );
  const prefs = useModelPickerPrefs();
  const rows = useMemo(() => modelRows(models, prefs, namespace || undefined), [models, prefs, namespace]);
  // One precedence, read twice: as text for the trigger, and as an id whenever
  // either half is present. Only an id gets a brand mark and the namespace fold
  // — "Agent default" is the VALUE an omitted `--model` produces, not a name.
  const label = requested?.id ?? currentModel ?? "Agent default";
  const labelId = requested?.id ?? currentModel;
  // The trigger prints the canonical name when the catalog declares one for
  // this exact id. `current_model` is a PROVIDER report and lives in a
  // different namespace from the switch catalog (measured: 9 matches in ~10,900
  // real assistant messages), so this usually misses and falls back to the id's
  // own spelling — which is correct, because the agent said that word.
  const declaredName = labelId
    ? (catalog.data?.find((option) => option.id === labelId)?.name ?? null)
    : null;

  const labelText = labelId ? (declaredName ?? modelLabel(labelId, namespace)) : label;

  const stateNote = requested
    ? "Requested model; waiting for the agent report"
    : currentModel
      ? `Reported current model: ${currentModel}`
      : "The agent has not reported its current model";

  useEffect(() => {
    if (requested && currentModel !== requested.reportedModel) setRequested(null);
  }, [currentModel, requested]);

  return (
    // The toolbar is now one native action group, so this control contributes a
    // trigger and a pending mark and nothing else. The permission mode moved
    // INTO the menu (below): on the row it was a lone lowercase word beside two
    // controls, which reads as decoration rather than as a reported fact.
    <div className="flex min-w-0 items-center gap-1">
      <Popover
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (!next) setListOpen(false);
        }}
      >
        {/* The tip's trigger is a wrapper span, so the popover trigger keeps the
            slot the composer theme keys on. */}
        <ControlTip tip={`Model. ${stateNote}`} suppressed={open}>
          <PopoverTrigger
            data-slot="model-selector-trigger"
            data-variant="outline"
            data-size="sm"
            disabled={controls.isPending}
            aria-label="Model"
            aria-description={stateNote}
            className={cn(modelSelectorTriggerVariants({ variant: "outline", size: "sm" }), "min-h-[24px] max-w-[240px]")}
            data-testid="composer-model-trigger"
          >
            {labelId && <ModelMark id={labelId} />}
            <span className="truncate">{labelText}</span>
            <ChevronDownIcon className="size-4 opacity-50" />
          </PopoverTrigger>
        </ControlTip>
        {requested && (
          <span
            aria-label="Requested model; waiting for the agent report"
            title="Requested model; waiting for the agent report"
            className="size-[6px] shrink-0 bg-primary"
            data-slot="status-dot"
            data-testid="composer-model-pending"
          />
        )}
        <PopoverContent
          align="start"
          sideOffset={6}
          className="bg-popover flex w-72 flex-col rounded-xl p-1"
          aria-label="Model and effort"
          data-testid="composer-model-menu"
        >
          <ModelMenuCurrent
            mark={labelId ? <ModelMark id={labelId} /> : undefined}
            name={labelText}
            description={
              requested
                ? "Requested; waiting for the agent report"
                : (models.find((model) => model.id === labelId)?.description ?? null)
            }
          />
          {controls.data?.permission_mode && (
            <div
              className="flex items-center justify-between gap-2 px-3 pb-2 text-xs text-content-tertiary"
              title="The permission mode this session prompts with by default"
              data-testid="composer-permission-mode"
            >
              <span>Permission mode</span>
              <span className="truncate">{controls.data.permission_mode}</span>
            </div>
          )}
          <ComposerEffort
            workspaceId={workspaceId}
            requested={requestedEffort}
            onRequested={(level) => {
              setRequestedEffort(level);
              setOpen(false);
            }}
          />
          <ModelMenuRule />
          <ModelSelector.Root
            models={models}
            value={requested?.id ?? (currentModel && ids.includes(currentModel) ? currentModel : "")}
            open={listOpen}
            onOpenChange={setListOpen}
            onValueChange={(id) => {
              setOpen(false);
              switchModel.mutate(id, {
                onSuccess: () => {
                  setRequested({ id, reportedModel: currentModel });
                  toast.success("Model request delivered", {
                    description: "Waiting for the agent to report its model.",
                  });
                },
                onError: (error) => {
                  toast.error("Couldn’t deliver model request", {
                    description: error.message,
                  });
                },
              });
            }}
          >
            <ModelSelector.Trigger
              variant="ghost"
              aria-label="More models"
              className={MODEL_MENU_ROW}
              data-testid="composer-more-models"
            >
              <ModelMenuRowText label="More models" />
            </ModelSelector.Trigger>
            <ModelSelector.Content
              side="right"
              align="start"
              searchable
              data-testid="composer-model-list"
              aria-label="Choose model"
              // Wider than the vendored w-72 so a name still reads beside three badges.
              className="w-96"
            >
              <div className="flex items-center" data-testid="model-picker-search">
                <div className="min-w-0 flex-1">
                  <ModelSelector.Search />
                </div>
                <ModelPickerMenu hasProviders={options.some((option) => option.section !== undefined)} />
              </div>
              <ModelSelector.List>
                <ModelSelector.Empty />
                {rows.map((group) => (
                  <ModelSelector.Group key={group.heading ?? ""} heading={group.heading}>
                    {group.options.map((model) => (
                      // The vendored row sizes itself: a name over its context window.
                      <ModelSelector.Item
                        key={model.id}
                        model={model}
                        title={model.id}
                        data-testid="composer-model-item"
                      >
                        {model.badge ? <ModelRowBody model={model} /> : undefined}
                      </ModelSelector.Item>
                    ))}
                  </ModelSelector.Group>
                ))}
              </ModelSelector.List>
            </ModelSelector.Content>
          </ModelSelector.Root>
        </PopoverContent>
      </Popover>
    </div>
  );
}
