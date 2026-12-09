import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router';
import { LoginPrompt } from '../components/LoginPrompt';

/**
 * Render wrapper giving a component under test the app's login dialog, which
 * the app shell mounts once and which needs a router. Pass as `{ wrapper }`.
 */
export function WithLoginPrompt({ children }: { children: ReactNode }) {
  return (
    <MemoryRouter>
      {children}
      <LoginPrompt />
    </MemoryRouter>
  );
}
