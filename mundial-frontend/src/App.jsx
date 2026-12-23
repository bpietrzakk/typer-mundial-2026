import { Suspense } from 'react';
import { BrowserRouter, Navigate, Routes, Route, useLocation } from 'react-router-dom';
import { AuthProvider } from './context/AuthContext';
import { ToastProvider } from './context/ToastContext';
import ErrorBoundary from './components/ErrorBoundary';
import PageFallback from './components/PageFallback';
import HomeRoute from './components/HomeRoute';
import ProtectedPage from './components/ProtectedPage';
// what a visitor without an account sees is in the first download
import Landing from './pages/Landing';
import Login from './pages/Login';
import Register from './pages/Register';
import NotFound from './pages/NotFound';
import { appScreen } from './utils/appScreens';
import { lazyPage } from './utils/lazyPage';

// navbar and the player's main screens: one chunk, asked for at start (main.jsx)
const AppLayout = appScreen('AppLayout');
const Dashboard = appScreen('Dashboard');
const Matches = appScreen('Matches');
const MyPredictions = appScreen('MyPredictions');
const League = appScreen('League');
const Ranking = appScreen('Ranking');
const Settings = appScreen('Settings');
const JoinByLink = appScreen('JoinByLink');

// rarely opened (or only once), each loads when opened
const ForgotPassword = lazyPage(() => import('./pages/ForgotPassword'));
const ResetPassword = lazyPage(() => import('./pages/ResetPassword'));
const VerifyEmail = lazyPage(() => import('./pages/VerifyEmail'));
const VerifyPending = lazyPage(() => import('./pages/VerifyPending'));
const Welcome = lazyPage(() => import('./pages/Welcome'));
const Rules = lazyPage(() => import('./pages/Rules'));
const BonusPicks = lazyPage(() => import('./pages/BonusPicks'));
const Admin = lazyPage(() => import('./pages/Admin'));

// the competitions page (following) is gone — old links open the matches,
// ?competition=… comes along (same filter on /matches)
function CompetitionsRedirect() {
  const { search } = useLocation();
  return <Navigate to={`/matches${search}`} replace />;
}

export default function App() {
  return (
    <ErrorBoundary>
    <BrowserRouter>
      <AuthProvider>
      <ToastProvider>
        {/* pages without the layout (auth, landing, welcome) */}
        <Suspense fallback={<PageFallback />}>
        <Routes>
          {/* public routes — no navbar */}
          <Route path="/login" element={<Login />} />
          <Route path="/register" element={<Register />} />
          <Route path="/forgot-password" element={<ForgotPassword />} />
          <Route path="/reset-password" element={<ResetPassword />} />
          <Route path="/verify-email" element={<VerifyEmail />} />
          <Route path="/verify-pending" element={<VerifyPending />} />

          {/* start: landing page for guests, dashboard when logged in */}
          <Route
            path="/"
            element={
              <HomeRoute guest={<Landing />}>
                <AppLayout><Dashboard /></AppLayout>
              </HomeRoute>
            }
          />

          {/* protected routes — with navbar */}
          <Route
            path="/matches"
            element={
              <ProtectedPage>
                <AppLayout><Matches /></AppLayout>
              </ProtectedPage>
            }
          />
          <Route
            path="/predictions"
            element={
              <ProtectedPage>
                <AppLayout><MyPredictions /></AppLayout>
              </ProtectedPage>
            }
          />
          <Route
            path="/ranking"
            element={
              <ProtectedPage>
                <AppLayout><Ranking /></AppLayout>
              </ProtectedPage>
            }
          />
          <Route path="/competitions" element={<CompetitionsRedirect />} />
          <Route
            path="/leagues"
            element={
              <ProtectedPage>
                <AppLayout><League /></AppLayout>
              </ProtectedPage>
            }
          />
          <Route
            path="/leagues/:id"
            element={
              <ProtectedPage>
                <AppLayout><League /></AppLayout>
              </ProtectedPage>
            }
          />
          {/* old Mundial bonus picks — read-only archive page */}
          <Route
            path="/bonus"
            element={
              <ProtectedPage>
                <AppLayout><BonusPicks /></AppLayout>
              </ProtectedPage>
            }
          />
          <Route
            path="/admin"
            element={
              <ProtectedPage>
                <AppLayout><Admin /></AppLayout>
              </ProtectedPage>
            }
          />

          <Route
            path="/settings"
            element={
              <ProtectedPage>
                <AppLayout><Settings /></AppLayout>
              </ProtectedPage>
            }
          />
          <Route
            path="/rules"
            element={
              <ProtectedPage>
                <AppLayout><Rules /></AppLayout>
              </ProtectedPage>
            }
          />
          {/* onboarding after sign-up without an invite — no navbar, full focus */}
          <Route
            path="/witaj"
            element={
              <ProtectedPage>
                <Welcome />
              </ProtectedPage>
            }
          />
          <Route
            path="/join/:code"
            element={
              <ProtectedPage>
                <AppLayout><JoinByLink /></AppLayout>
              </ProtectedPage>
            }
          />
          {/* anything else */}
          <Route path="*" element={<NotFound />} />
        </Routes>
        </Suspense>
      </ToastProvider>
      </AuthProvider>
    </BrowserRouter>
    </ErrorBoundary>
  );
}
