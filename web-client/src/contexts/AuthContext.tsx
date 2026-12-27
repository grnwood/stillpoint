import React, { createContext, useContext, useState, useEffect, useRef } from 'react';
import { API_BASE_URL, APIClient } from '../lib/api';

interface Vault {
  name: string;
  path: string;
}

interface AuthContextType {
  isAuthenticated: boolean;
  isLoading: boolean;
  user: { username: string; is_admin: boolean } | null;
  authConfigured: boolean;
  vaultSelected: boolean;
  activeVault: Vault | null;
  knownVaults: Vault[];
  client: APIClient | null;
  selectionError: string;
  selectVault: (vault: Vault) => Promise<void>;
  showVaultPicker: () => void;
  setup: (username: string, password: string) => Promise<void>;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);
const historyKey = `stillpoint.vault.history.${API_BASE_URL}`;
const activeKey = `stillpoint.vault.active.${API_BASE_URL}`;
const tokenPrefix = `stillpoint.vault.tokens.${JSON.stringify([API_BASE_URL]).slice(0, -1)},`;

function loadHistory(): Vault[] {
  try {
    const stored = JSON.parse(localStorage.getItem(historyKey) || '[]');
    return Array.isArray(stored) ? stored.filter((vault) => typeof vault?.path === 'string' && typeof vault?.name === 'string') : [];
  } catch {
    return [];
  }
}

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [user, setUser] = useState<AuthContextType['user']>(null);
  const [authConfigured, setAuthConfigured] = useState(false);
  const [activeVault, setActiveVault] = useState<Vault | null>(null);
  const [knownVaults, setKnownVaults] = useState(loadHistory);
  const [client, setClient] = useState<APIClient | null>(null);
  const [selectionError, setSelectionError] = useState('');
  const clients = useRef(new Map<string, APIClient>());
  const initialized = useRef(false);

  const rememberVault = (vault: Vault) => {
    setKnownVaults((previous) => {
      const next = [...previous.filter((entry) => entry.path !== vault.path), vault];
      localStorage.setItem(historyKey, JSON.stringify(next));
      return next;
    });
  };

  const checkAuth = async (nextClient: APIClient, vault: Vault) => {
    const status = await nextClient.authStatus();
    if (!status.vault_selected) throw new Error('Vault is no longer selected');
    setAuthConfigured(status.configured);
    if (!status.enabled) {
      setUser({ username: 'admin', is_admin: true });
      setIsAuthenticated(true);
      rememberVault(vault);
      return;
    }
    try {
      const currentUser = await nextClient.me();
      setUser(currentUser);
      setIsAuthenticated(true);
      rememberVault(vault);
    } catch {
      setUser(null);
      setIsAuthenticated(false);
    }
  };

  const showVaultPicker = () => {
    sessionStorage.removeItem(activeKey);
    setIsAuthenticated(false);
    setUser(null);
    setActiveVault(null);
    setClient(null);
    setAuthConfigured(false);
  };

  const selectVault = async (vault: Vault) => {
    setSelectionError('');
    setIsLoading(true);
    try {
      let nextClient = clients.current.get(vault.path);
      if (!nextClient) {
        nextClient = new APIClient(vault.path);
        clients.current.set(vault.path, nextClient);
      }
      await nextClient.selectVault(vault.path);
      setIsAuthenticated(false);
      setUser(null);
      setClient(nextClient);
      setActiveVault(vault);
      await checkAuth(nextClient, vault);
      sessionStorage.setItem(activeKey, JSON.stringify(vault));
    } catch (error) {
      showVaultPicker();
      setSelectionError(error instanceof Error ? error.message : 'Failed to select vault');
      throw error;
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    if (initialized.current) return;
    initialized.current = true;
    const stored = sessionStorage.getItem(activeKey);
    if (stored) {
      try {
        const vault: Vault = JSON.parse(stored);
        if (typeof vault.path === 'string' && typeof vault.name === 'string') {
          void selectVault(vault).catch(() => showVaultPicker());
          return;
        }
      } catch { /* Return to the picker if the stored choice is invalid. */ }
    }
    setIsLoading(false);
  }, []);

  const setup = async (username: string, password: string) => {
    if (!client || !activeVault) throw new Error('Select a vault first');
    await client.setup(username, password);
    await checkAuth(client, activeVault);
  };

  const login = async (username: string, password: string) => {
    if (!client || !activeVault) throw new Error('Select a vault first');
    await client.login(username, password);
    await checkAuth(client, activeVault);
  };

  const logout = async () => {
    // Logout is local for this API. Clear every stored vault session immediately.
    for (const vaultClient of clients.current.values()) vaultClient.clearTokens();
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith(tokenPrefix)) sessionStorage.removeItem(key);
    }
    localStorage.removeItem('access_token');
    localStorage.removeItem('refresh_token');
    showVaultPicker();
  };

  return (
    <AuthContext.Provider value={{
      isAuthenticated, isLoading, user, authConfigured, vaultSelected: activeVault !== null,
      activeVault, knownVaults, client, selectionError, selectVault, showVaultPicker, setup, login, logout,
    }}>
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (!context) throw new Error('useAuth must be used within AuthProvider');
  return context;
};
