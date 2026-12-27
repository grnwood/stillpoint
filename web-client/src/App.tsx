import { useEffect } from 'react';
import { AuthProvider, useAuth } from './contexts/AuthContext';
import { API_BASE_URL } from './lib/api';
import type { SyncManager } from './lib/sync';
import { LoginPage } from './pages/LoginPage';
import { HomePage } from './pages/HomePage';
import './App.css';

function AppContent() {
  const { isAuthenticated, isLoading, user, client, activeVault, knownVaults, selectVault, showVaultPicker, logout } = useAuth();
  const vaultKey = JSON.stringify([API_BASE_URL, activeVault?.path, user?.username]);

  useEffect(() => {
    if (!isAuthenticated || !client) return;
    let cancelled = false;
    let manager: SyncManager | undefined;
    void import('./lib/sync').then(({ SyncManager }) => {
      if (cancelled) return;
      manager = new SyncManager(client, vaultKey);
      return manager.startSync();
    }).catch((err) => console.error('Sync start failed:', err));
    return () => {
      cancelled = true;
      manager?.stopSync();
    };
  }, [isAuthenticated, client, vaultKey]);

  if (isLoading) {
    return (
      <div style={{ 
        display: 'flex', 
        alignItems: 'center', 
        justifyContent: 'center', 
        minHeight: '100vh' 
      }}>
        Loading...
      </div>
    );
  }

  if (!isAuthenticated || !client || !activeVault) {
    return <LoginPage />;
  }

  return (
    <div>
      <HomePage
        key={vaultKey}
        apiClient={client}
        vaultKey={vaultKey}
        activeVault={activeVault}
        knownVaults={knownVaults}
        onSwitchVault={(vault) => { void selectVault(vault).catch(() => {}); }}
        onChooseVault={showVaultPicker}
        headerLeft={<div style={{ fontWeight: 'bold' }}>StillPoint</div>}
        onLogout={logout}
      />
    </div>
  );
}

function App() {
  return (
    <AuthProvider>
      <AppContent />
    </AuthProvider>
  );
}

export default App;
