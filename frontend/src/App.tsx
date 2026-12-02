import { Link, Navigate, Route, Routes } from 'react-router'
import Home from './pages/Home'
import NotFound from './pages/NotFound'

// Router shell. SPA pages live under /app/* because nginx sends every other
// /[A-Za-z0-9_-]{3,32} path to the API as a short code.
export default function App() {
  return (
    <main>
      <header>
        <h1><Link to="/">shrt</Link></h1>
        <p className="sub">Short links, fast redirects.</p>
      </header>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/app" element={<Navigate to="/" replace />} />
        <Route path="*" element={<NotFound />} />
      </Routes>
      <footer>
        <a href="/docs">API</a>
      </footer>
    </main>
  )
}
