import { useCallback, useState } from "react";
import type { ProviderKeyStatus, WorkspaceTransport } from "../types/workspace";

/** API key status per provider, and the calls that save, test and remove keys. */
export function useProviderKeys(client: WorkspaceTransport) {
  const [providers, setProviders] = useState<ProviderKeyStatus[]>([]);
  const [storePath, setStorePath] = useState("");

  const load = useCallback(async () => {
    if (!client.listProviderKeys) return;
    try {
      const data = await client.listProviderKeys();
      setProviders(data.providers);
      setStorePath(data.storePath);
    } catch {
      // An older bridge without key routes: leave key management hidden.
      setProviders([]);
    }
  }, [client]);

  const apply = useCallback((status: ProviderKeyStatus) => {
    setProviders((prev) => prev.map((p) => (p.provider === status.provider ? status : p)));
  }, []);

  const save = useCallback(
    async (provider: string, key: string) => {
      if (!client.saveProviderKey) throw new Error("This bridge cannot save API keys.");
      const result = await client.saveProviderKey(provider, key);
      apply(result.status);
      return result.check;
    },
    [apply, client],
  );

  const test = useCallback(
    async (provider: string) => {
      if (!client.testProviderKey) throw new Error("This bridge cannot test API keys.");
      const result = await client.testProviderKey(provider);
      apply(result.status);
      return result.check;
    },
    [apply, client],
  );

  const remove = useCallback(
    async (provider: string) => {
      if (!client.removeProviderKey) throw new Error("This bridge cannot remove API keys.");
      const result = await client.removeProviderKey(provider);
      apply(result.status);
    },
    [apply, client],
  );

  const reset = useCallback(() => setProviders([]), []);
  const canManage = Boolean(client.listProviderKeys) && providers.length > 0;

  return { providers, storePath, canManage, load, save, test, remove, reset };
}

export type ProviderKeys = ReturnType<typeof useProviderKeys>;
