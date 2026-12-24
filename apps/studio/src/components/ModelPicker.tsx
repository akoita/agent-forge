import { Check, ChevronDown, Search } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import type { ModelHealth, SessionConfigOption, SessionConfigSelectOption } from "../types/acp";
import { groupModels, modelChoice } from "../utils/modelGroups";
import { healthLabel } from "./ModelHealthNotice";

interface ModelPickerProps {
  option: SessionConfigOption;
  title: string;
  health?: ModelHealth;
  /** Providers without an API key. */
  keylessProviders?: ReadonlySet<string>;
  disabled?: boolean;
  onChange: (value: string) => void;
}

const WIDTH = 380;
const MAX_HEIGHT = 460;
const EDGE = 8;

/** Beside the chip, inside the window, on whichever side has more room. */
function placeBeside(anchor: DOMRect): CSSProperties {
  const width = Math.min(WIDTH, window.innerWidth - 2 * EDGE);
  const left = Math.max(EDGE, Math.min(anchor.left, window.innerWidth - width - EDGE));
  const above = anchor.top - 2 * EDGE;
  const below = window.innerHeight - anchor.bottom - 2 * EDGE;
  return above >= below
    ? { left, width, bottom: window.innerHeight - anchor.top + 6, maxHeight: Math.min(MAX_HEIGHT, above) }
    : { left, width, top: anchor.bottom + 6, maxHeight: Math.min(MAX_HEIGHT, below) };
}

/** The model chip: opens the models grouped by company, with a filter. */
export function ModelPicker({ option, title, health, keylessProviders, disabled = false, onChange }: ModelPickerProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState<string | null>(null);
  const [place, setPlace] = useState<CSSProperties>({});
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const activeRef = useRef<HTMLButtonElement>(null);
  const id = useId();

  const groups = useMemo(
    () => (open ? groupModels(option.options, keylessProviders, query) : []),
    [keylessProviders, open, option.options, query],
  );
  const choices = groups.flatMap((group) => group.choices);
  const activeValue = choices.some((choice) => choice.value === active) ? active : (choices[0]?.value ?? null);
  const optionId = (value: string): string => `${id}-${choices.findIndex((choice) => choice.value === value)}`;

  const selected = option.options.find((choice) => choice.value === option.currentValue);
  const current = selected ? modelChoice(selected, keylessProviders) : null;

  // A turn that starts while the list is open locks the model.
  const shown = open && !disabled;

  useLayoutEffect(() => {
    if (!shown) return undefined;
    const update = (): void => {
      if (triggerRef.current) setPlace(placeBeside(triggerRef.current.getBoundingClientRect()));
    };
    update();
    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, [shown]);

  useEffect(() => {
    if (!shown) return undefined;
    const onDown = (event: MouseEvent): void => {
      const target = event.target as Node;
      if (!popoverRef.current?.contains(target) && !triggerRef.current?.contains(target)) setOpen(false);
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [shown]);

  useEffect(() => {
    if (shown) activeRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [activeValue, shown]);

  const toggle = (): void => {
    setQuery("");
    setActive(option.currentValue);
    setOpen(!shown);
  };

  const close = (): void => {
    setOpen(false);
    triggerRef.current?.focus();
  };

  const pick = (value: string): void => {
    close();
    if (value !== option.currentValue) onChange(value);
  };

  const onKeyDown = (event: KeyboardEvent): void => {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === "Tab") {
      event.preventDefault();
      close();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (choices.length === 0) return;
      const at = choices.findIndex((choice) => choice.value === activeValue);
      const step = event.key === "ArrowDown" ? 1 : -1;
      setActive(choices[(at + step + choices.length) % choices.length].value);
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (activeValue) pick(activeValue);
    }
  };

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className="composer-chip composer-chip-model"
        aria-label={`${option.name}: ${current?.label ?? option.currentValue}${current?.via ? ` via ${current.via}` : ""}`}
        aria-haspopup="dialog"
        aria-expanded={shown}
        title={title}
        disabled={disabled}
        onClick={toggle}
      >
        {health && health.status !== "unknown" ? (
          <span
            className={`health-dot health-${health.status}`}
            role="img"
            aria-label={healthLabel(health)}
            title={healthLabel(health)}
          />
        ) : null}
        <span className="model-chip-label">{current?.label ?? option.currentValue}</span>
        {current?.via ? <span className="model-chip-via">{current.via}</span> : null}
        <ChevronDown size={12} strokeWidth={1.8} aria-hidden="true" />
      </button>
      {shown
        ? createPortal(
            <div
              ref={popoverRef}
              className="model-picker"
              role="dialog"
              aria-label="Choose a model"
              style={place}
              onKeyDown={onKeyDown}
            >
              <div className="model-picker-search">
                <Search size={14} strokeWidth={1.8} aria-hidden="true" />
                <input
                  type="text"
                  role="combobox"
                  aria-label="Filter models"
                  aria-expanded="true"
                  aria-controls={`${id}-list`}
                  aria-activedescendant={activeValue ? optionId(activeValue) : undefined}
                  aria-autocomplete="list"
                  placeholder="Filter by model or company"
                  autoComplete="off"
                  spellCheck={false}
                  autoFocus
                  value={query}
                  onChange={(event) => {
                    setQuery(event.target.value);
                    setActive(null);
                  }}
                />
              </div>
              <div className="model-picker-list" role="listbox" id={`${id}-list`} aria-label="Models">
                {groups.map((group) => (
                  <div key={group.company} role="group" aria-label={group.company || "Models"} className="model-picker-group">
                    {group.company ? (
                      <div className="model-picker-company" aria-hidden="true">
                        <span>{group.company}</span>
                        {group.keyless ? <span className="model-picker-nokey">Needs an API key</span> : null}
                      </div>
                    ) : null}
                    {group.choices.map((choice) => (
                      <button
                        key={choice.value}
                        ref={choice.value === activeValue ? activeRef : undefined}
                        type="button"
                        role="option"
                        id={optionId(choice.value)}
                        tabIndex={-1}
                        aria-selected={choice.value === option.currentValue}
                        className={`model-picker-item${choice.value === activeValue ? " is-active" : ""}${choice.keyless ? " is-keyless" : ""}`}
                        title={choice.value}
                        onMouseDown={(event) => event.preventDefault()}
                        onMouseMove={() => setActive(choice.value)}
                        onClick={() => pick(choice.value)}
                      >
                        <span className="model-picker-check">
                          {choice.value === option.currentValue ? <Check size={14} aria-hidden="true" /> : null}
                        </span>
                        <span className="model-picker-name">{choice.label}</span>
                        {choice.via ? <span className="model-picker-via">via {choice.via}</span> : null}
                        {choice.keyless ? (
                          <span className={group.keyless ? "sr-only" : "model-picker-nokey"}>No key</span>
                        ) : null}
                        {choice.price ? (
                          <span className="model-picker-price">
                            <span className="sr-only">Price </span>
                            {choice.price}
                          </span>
                        ) : null}
                      </button>
                    ))}
                  </div>
                ))}
                {choices.length === 0 ? <p className="model-picker-empty">No model matches “{query}”.</p> : null}
              </div>
              {choices.some((choice) => choice.price) ? (
                <div className="model-picker-note">Input / output price per million tokens</div>
              ) : null}
            </div>,
            document.body,
          )
        : null}
    </>
  );
}

/** The same groups for a native select. Options without a company stay ungrouped. */
export function GroupedOptions({ options }: { options: SessionConfigSelectOption[] }) {
  if (!options.some((option) => option._meta?.agentForge?.company)) {
    return options.map((option) => (
      <option key={option.value} value={option.value}>
        {option.name}
      </option>
    ));
  }
  return groupModels(options).map((group) => (
    <optgroup key={group.company} label={group.company || "Other"}>
      {group.choices.map((choice) => (
        <option key={choice.value} value={choice.value}>
          {choice.via ? `${choice.label} (via ${choice.via})` : choice.label}
        </option>
      ))}
    </optgroup>
  ));
}
