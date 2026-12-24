import { useAuth } from '../hooks/useAuth';
import AuthLoading from './AuthLoading';
import { useAppStarting } from '../utils/appScreens';

// "/" for everybody: guests get the landing page, logged in players the app
export default function HomeRoute({ guest, children }) {
  const { isLoggedIn } = useAuth();

  if (useAppStarting()) return <AuthLoading />;

  return isLoggedIn ? children : guest;
}
