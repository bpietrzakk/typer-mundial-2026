import { ProtectedRoute } from '../context/AuthContext';
import { useAppStarting } from '../utils/appScreens';
import AuthLoading from './AuthLoading';

// ProtectedRoute with the "waking up the server" spinner while the app starts;
// the redirect to /login (or /register for invites) stays in ProtectedRoute
export default function ProtectedPage({ children }) {
  if (useAppStarting()) return <AuthLoading />;
  return <ProtectedRoute>{children}</ProtectedRoute>;
}
