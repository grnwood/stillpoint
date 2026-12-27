import React, { useEffect, useState } from 'react';
import { useAuth } from '../contexts/AuthContext';
import { apiClient } from '../lib/api';

function PasswordInput({ id, value, onChange, minLength, autoComplete }: React.InputHTMLAttributes<HTMLInputElement>) {
  const [visible, setVisible] = useState(false);

  return (
    <div style={{ position: 'relative' }}>
      <input
        id={id}
        type={visible ? 'text' : 'password'}
        value={value}
        onChange={onChange}
        minLength={minLength}
        autoComplete={autoComplete}
        autoCapitalize="none"
        spellCheck={false}
        required
        style={{
          width: '100%',
          boxSizing: 'border-box',
          minHeight: '44px',
          padding: '10px 48px 10px 10px',
          fontSize: '16px',
          border: '1px solid #ddd',
          borderRadius: '4px'
        }}
      />
      <button
        type="button"
        aria-label={visible ? 'Hide password' : 'Show password'}
        title={visible ? 'Hide password' : 'Show password'}
        aria-controls={id}
        onClick={() => setVisible(!visible)}
        style={{
          position: 'absolute',
          right: 0,
          top: 0,
          bottom: 0,
          width: '44px',
          display: 'grid',
          placeItems: 'center',
          padding: 0,
          color: 'inherit',
          background: 'transparent',
          border: 'none'
        }}
      >
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z" />
          <circle cx="12" cy="12" r="3" />
          {visible && <path d="M3 3l18 18" />}
        </svg>
      </button>
    </div>
  );
}

export const LoginPage: React.FC = () => {
  const { authConfigured, vaultSelected, activeVault, selectionError, selectVault, showVaultPicker, setup, login } = useAuth();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [serverPassword, setServerPassword] = useState('');
  const [showServerPasswordPrompt, setShowServerPasswordPrompt] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [vaults, setVaults] = useState<Array<{ name: string; path: string }>>([]);
  const [vaultsRoot, setVaultsRoot] = useState('');
  const [newVaultName, setNewVaultName] = useState('');

  useEffect(() => {
    if (!vaultSelected) {
      loadVaults().catch((err) => {
        // If 403, need server password
        if (err.status === 403) {
          setShowServerPasswordPrompt(true);
          setError('Server admin password required');
        } else {
          setError(err.message || 'Failed to load vaults');
        }
      });
    }
  }, [vaultSelected]);

  const loadVaults = async () => {
    const response = await apiClient.listVaults();
    setVaults(response.vaults);
    setVaultsRoot(response.root);
    setShowServerPasswordPrompt(false);
  };

  const handleServerPasswordSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      await apiClient.setServerPassword(serverPassword);
      await loadVaults();
    } catch (err: any) {
      setError(err.message || 'Invalid server password');
    } finally {
      setLoading(false);
    }
  };

  const handleSelectVault = async (vault: { name: string; path: string }) => {
    setError('');
    setLoading(true);
    try {
      await selectVault(vault);
    } catch (err: any) {
      setError(err.message || 'Failed to select vault');
    } finally {
      setLoading(false);
    }
  };

  const handleCreateVault = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      const created = await apiClient.createVault(newVaultName.trim());
      setNewVaultName('');
      await selectVault({ name: created.name, path: created.path });
    } catch (err: any) {
      setError(err.message || 'Failed to create vault');
    } finally {
      setLoading(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    setLoading(true);

    try {
      if (authConfigured) {
        await login(username, password);
      } else {
        await setup(username, password);
      }
    } catch (err: any) {
      setError(err.message || 'Authentication failed');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={{ 
      display: 'flex', 
      flexDirection: 'column', 
      alignItems: 'center', 
      justifyContent: 'center', 
      minHeight: '100vh',
      padding: '20px'
    }}>
      <div style={{ 
        width: '100%', 
        maxWidth: '400px',
        padding: '30px',
        border: '1px solid #ddd',
        borderRadius: '8px'
      }}>
        {showServerPasswordPrompt && (
          <>
            <h1 style={{ textAlign: 'center', marginBottom: '20px' }}>Server Password Required</h1>
            <p style={{ marginBottom: '20px', color: '#666' }}>
              This server requires an admin password for vault operations.
            </p>
            <form onSubmit={handleServerPasswordSubmit}>
              <div style={{ marginBottom: '12px' }}>
                <label htmlFor="server-password" style={{ display: 'block', marginBottom: '5px' }}>Server Admin Password</label>
                <PasswordInput
                  id="server-password"
                  value={serverPassword}
                  onChange={(e) => setServerPassword(e.target.value)}
                  autoComplete="current-password"
                />
              </div>
              {error && <p style={{ color: 'red', marginBottom: '12px' }}>{error}</p>}
              <button
                type="submit"
                disabled={loading}
                style={{
                  width: '100%',
                  padding: '12px',
                  fontSize: '16px',
                  backgroundColor: '#222',
                  color: 'white',
                  border: 'none',
                  borderRadius: '4px',
                  cursor: loading ? 'not-allowed' : 'pointer',
                  opacity: loading ? 0.6 : 1
                }}
              >
                {loading ? 'Verifying...' : 'Continue'}
              </button>
            </form>
          </>
        )}

        {!vaultSelected && !showServerPasswordPrompt && (
          <>
            <h1 style={{ textAlign: 'center', marginBottom: '20px' }}>Select a Vault</h1>
            <p style={{ marginBottom: '20px', color: '#666' }}>
              Vaults root: <strong>{vaultsRoot || 'Loading...'}</strong>
            </p>
            {vaults.length > 0 ? (
              <div style={{ marginBottom: '20px' }}>
                {vaults.map((vault) => (
                  <button
                    key={vault.path}
                    type="button"
                    onClick={() => handleSelectVault(vault)}
                    disabled={loading}
                    style={{
                      width: '100%',
                      padding: '10px',
                      marginBottom: '8px',
                      fontSize: '16px',
                      backgroundColor: '#222',
                      color: '#fff',
                      border: '1px solid #222',
                      borderRadius: '4px',
                      cursor: loading ? 'not-allowed' : 'pointer',
                      textAlign: 'left'
                    }}
                  >
                    {vault.name}
                  </button>
                ))}
              </div>
            ) : (
              <p style={{ marginBottom: '20px', color: '#666' }}>No vaults found.</p>
            )}

            {(error || selectionError) && <p role="alert" style={{ color: 'red', marginBottom: '12px' }}>{error || selectionError}</p>}
            <form onSubmit={handleCreateVault}>
              <div style={{ marginBottom: '12px' }}>
                <label style={{ display: 'block', marginBottom: '5px' }}>New vault name</label>
                <input
                  type="text"
                  value={newVaultName}
                  onChange={(e) => setNewVaultName(e.target.value)}
                  required
                  minLength={1}
                  style={{
                    width: '100%',
                    padding: '10px',
                    fontSize: '16px',
                    border: '1px solid #ddd',
                    borderRadius: '4px'
                  }}
                />
              </div>
              <button
                type="submit"
                disabled={loading || !newVaultName.trim()}
                style={{
                  width: '100%',
                  padding: '12px',
                  fontSize: '16px',
                  backgroundColor: '#222',
                  color: 'white',
                  border: 'none',
                  borderRadius: '4px',
                  cursor: loading ? 'not-allowed' : 'pointer',
                  opacity: loading ? 0.6 : 1
                }}
              >
                {loading ? 'Please wait...' : 'Create Vault'}
              </button>
            </form>
          </>
        )}

        {vaultSelected && (
          <>
            <button type="button" onClick={showVaultPicker} disabled={loading} style={{ marginBottom: '16px' }}>
              Choose another vault
            </button>
            <h1 style={{ textAlign: 'center', marginBottom: '30px' }}>
              {authConfigured ? 'Login' : 'Setup'} - {activeVault?.name || 'StillPoint'}
            </h1>
            
            {!authConfigured && (
              <p style={{ marginBottom: '20px', color: '#666' }}>
                Create your admin account to get started.
              </p>
            )}

            <form onSubmit={handleSubmit}>
          <div style={{ marginBottom: '20px' }}>
            <label style={{ display: 'block', marginBottom: '5px' }}>Username</label>
            <input
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              required
              minLength={3}
              style={{
                width: '100%',
                padding: '10px',
                fontSize: '16px',
                border: '1px solid #ddd',
                borderRadius: '4px'
              }}
            />
          </div>

          <div style={{ marginBottom: '20px' }}>
            <label htmlFor="vault-password" style={{ display: 'block', marginBottom: '5px' }}>Password</label>
            <PasswordInput
              id="vault-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              minLength={8}
              autoComplete={authConfigured ? 'current-password' : 'new-password'}
            />
          </div>

          {error && (
            <div style={{ 
              marginBottom: '20px', 
              padding: '10px', 
              backgroundColor: '#fee', 
              color: '#c00',
              borderRadius: '4px'
            }}>
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            style={{
              width: '100%',
              padding: '12px',
              fontSize: '16px',
              backgroundColor: '#222',
              color: 'white',
              border: 'none',
              borderRadius: '4px',
              cursor: loading ? 'not-allowed' : 'pointer',
              opacity: loading ? 0.6 : 1
            }}
          >
            {loading ? 'Please wait...' : (authConfigured ? 'Login' : 'Create Account')}
          </button>
        </form>
        </>
        )}
      </div>
    </div>
  );
};
