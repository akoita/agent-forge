import type { SessionConfigSelectOption } from "../types/acp";

export interface ModelChoice {
  value: string;
  /** The model id without the vendor prefix its group heading already gives. */
  label: string;
  company: string;
  provider: string;
  /** Set when a gateway serves the model, not the company's own API. */
  via: string | null;
  /** The provider has no API key yet. */
  keyless: boolean;
  /** USD per million tokens, "$0.10 / $0.50", or empty when unknown. */
  price: string;
}

export interface ModelGroup {
  company: string;
  choices: ModelChoice[];
  /** No model of this company can run until a key is added. */
  keyless: boolean;
}

/** Providers that serve other companies' models. */
const GATEWAYS: Record<string, string> = { openrouter: "OpenRouter" };

function usd(amount: number): string {
  if (Number.isInteger(amount)) return `$${amount}`;
  return `$${amount.toFixed(amount < 0.1 ? 3 : 2)}`;
}

/** One model choice as the picker shows it. */
export function modelChoice(
  option: SessionConfigSelectOption,
  keyless: ReadonlySet<string> = new Set(),
): ModelChoice {
  const details = option._meta?.agentForge;
  if (!details) {
    // A bridge that sends no details: show the name it gave.
    return { value: option.value, label: option.name, company: "", provider: "", via: null, keyless: false, price: "" };
  }
  const { company, provider, inputPerMillion, outputPerMillion } = details;
  const via = GATEWAYS[provider] ?? null;
  return {
    value: option.value,
    label: via ? option.value.replace(/^[^/]+\//, "") : option.value,
    company,
    provider,
    via,
    keyless: keyless.has(provider),
    price:
      inputPerMillion === undefined || outputPerMillion === undefined
        ? ""
        : `${usd(inputPerMillion)} / ${usd(outputPerMillion)}`,
  };
}

/**
 * Models by company, A to Z, with companies that still need a key last. The
 * cheapest model comes first in each; those without a known price come last.
 */
export function groupModels(
  options: SessionConfigSelectOption[],
  keyless: ReadonlySet<string> = new Set(),
  query = "",
): ModelGroup[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const cost = new Map(
    options.map((option) => {
      const details = option._meta?.agentForge;
      return [option.value, (details?.inputPerMillion ?? Infinity) + (details?.outputPerMillion ?? Infinity)];
    }),
  );
  const byCompany = new Map<string, ModelChoice[]>();
  for (const option of options) {
    const choice = modelChoice(option, keyless);
    const text = `${choice.value} ${choice.label} ${choice.company} ${choice.provider}`.toLowerCase();
    if (!words.every((word) => text.includes(word))) continue;
    byCompany.set(choice.company, [...(byCompany.get(choice.company) ?? []), choice]);
  }
  return [...byCompany]
    .map(([company, choices]) => ({
      company,
      keyless: choices.every((choice) => choice.keyless),
      choices: choices.sort((a, b) => {
        const [left, right] = [cost.get(a.value)!, cost.get(b.value)!];
        // At one price, the company's own API comes before a gateway to it.
        if (left === right) return Number(Boolean(a.via)) - Number(Boolean(b.via)) || a.label.localeCompare(b.label);
        return left - right;
      }),
    }))
    .sort((a, b) => Number(a.keyless) - Number(b.keyless) || a.company.localeCompare(b.company));
}
