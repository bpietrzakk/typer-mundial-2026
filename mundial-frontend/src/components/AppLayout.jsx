import { Suspense } from 'react';
import Navbar from './Navbar';
import InstallPrompt from './InstallPrompt';
import PageFallback from './PageFallback';

// layout wrapper — navbar + page content for authenticated routes.
// the navbar stays while a lazy page loads
export default function AppLayout({ children }) {
  return (
    <div className="min-h-screen flex flex-col">
      <Navbar />
      <main className="flex-1">
        <Suspense fallback={<PageFallback />}>{children}</Suspense>
      </main>
      <InstallPrompt />
    </div>
  );
}
