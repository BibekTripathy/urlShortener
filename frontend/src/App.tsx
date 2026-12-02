import { Navigate, Route, Routes } from 'react-router'
import { AuthProvider } from './auth'
import { Header } from './components/Header'
import Bulk from './pages/Bulk'
import Dashboard from './pages/Dashboard'
import Domains from './pages/Domains'
import Home from './pages/Home'
import LinkStatsPage from './pages/LinkStats'
import Login from './pages/Login'
import NotFound from './pages/NotFound'
import Register from './pages/Register'

// Router shell. SPA pages live under /app/* because nginx sends every other
// /[A-Za-z0-9_-]{3,32} path to the API as a short code.
export default function App() {
  return (
    <AuthProvider>
      <main>
        <Header />
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/app" element={<Navigate to="/" replace />} />
          <Route path="/app/login" element={<Login />} />
          <Route path="/app/register" element={<Register />} />
          <Route path="/app/dashboard" element={<Dashboard />} />
          <Route path="/app/links/:code" element={<LinkStatsPage />} />
          <Route path="/app/domains" element={<Domains />} />
          <Route path="/app/bulk" element={<Bulk />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
        <footer>
          <a href="/docs">API</a>
        </footer>
      </main>
    </AuthProvider>
  )
}
