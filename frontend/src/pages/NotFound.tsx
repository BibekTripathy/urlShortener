import { Link } from 'react-router'

export default function NotFound() {
  return (
    <section className="not-found">
      <h2>Page not found</h2>
      <p>There's nothing here.</p>
      <Link to="/">Back home</Link>
    </section>
  )
}
