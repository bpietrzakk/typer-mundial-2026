import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { loadAppScreens } from './utils/appScreens';
import { registerServiceWorker } from './utils/serviceWorker';
import './index.css';

// asked for at once, next to /auth/me: a player doesn't wait for one after the
// other, a guest has it by the time they have logged in or signed up.
// a failure is quiet here, the screen that needs it deals with it
loadAppScreens().catch(() => {});

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>
);

registerServiceWorker();
