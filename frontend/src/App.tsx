import { Navigate, Route, Routes } from 'react-router'
import { AuthProvider } from './auth'
import { Shell } from './components/Shell'
import AdminReports from './pages/AdminReports'
import Bulk from './pages/Bulk'
import Dashboard from './pages/Dashboard'
import Domains from './pages/Domains'
import ForgotPassword from './pages/ForgotPassword'
import Home from './pages/Home'
import LinkStatsPage from './pages/LinkStats'
import Login from './pages/Login'
import NotFound from './pages/NotFound'
import Privacy from './pages/Privacy'
import Register from './pages/Register'
import Report from './pages/Report'
import ResetPassword from './pages/ResetPassword'
import Settings from './pages/Settings'
import VerifyEmail from './pages/VerifyEmail'

// Router shell. SPA pages live under /app/* because nginx sends every other
// /[A-Za-z0-9_-]{3,32} path to the API as a short code.
export default function App() {
  return (
    <AuthProvider>
      <Shell>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/app" element={<Navigate to="/app/dashboard" replace />} />
          <Route path="/app/login" element={<Login />} />
          <Route path="/app/register" element={<Register />} />
          <Route path="/app/dashboard" element={<Dashboard />} />
          <Route path="/app/links/:code" element={<LinkStatsPage />} />
          <Route path="/app/domains" element={<Domains />} />
          <Route path="/app/bulk" element={<Bulk />} />
          {/* Public: reached from emails / the short-link interstitial, often without a session. */}
          <Route path="/app/verify-email" element={<VerifyEmail />} />
          <Route path="/app/forgot-password" element={<ForgotPassword />} />
          <Route path="/app/reset-password" element={<ResetPassword />} />
          <Route path="/app/privacy" element={<Privacy />} />
          <Route path="/app/report" element={<Report />} />
          {/* Login-guarded inside the page, like Dashboard/Bulk/Domains. */}
          <Route path="/app/settings" element={<Settings />} />
          <Route path="/app/admin/reports" element={<AdminReports />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </Shell>
    </AuthProvider>
  )
}
