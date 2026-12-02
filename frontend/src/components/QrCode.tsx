import { useEffect, useState } from 'react'
import { getQr, QR_FORMATS, type QrFormat } from '../api'

const DOWNLOAD_SIZE = 1024

/** Save a Blob through a temporary object URL (works for auth-gated responses). */
function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

/** QR preview (SVG) for one of my links, with SVG and PNG download buttons. */
export function QrCode({ code, size = 192, domainId }: {
  code: string; size?: number
  /** The link's domain, so a code I own on several domains resolves to this one. */
  domainId?: number
}) {
  const [src, setSrc] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<QrFormat | null>(null)

  useEffect(() => {
    let live = true
    let url: string | null = null
    getQr(code, 'svg', size, domainId).then(
      (blob) => {
        if (!live) return
        url = URL.createObjectURL(blob)
        setSrc(url)
      },
      (e: Error) => { if (live) setError(e.message) },
    )
    return () => {
      live = false
      if (url) URL.revokeObjectURL(url)
    }
  }, [code, size, domainId])

  const download = async (format: QrFormat) => {
    setBusy(format)
    try {
      saveBlob(await getQr(code, format, DOWNLOAD_SIZE, domainId), `qr-${code}.${format}`)
      setError(null)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="qr" role="group" aria-label={`QR code for ${code}`}>
      {src ? (
        <img src={src} alt={`QR code for ${code}`} width={size} height={size} />
      ) : (
        !error && <p className="hint" role="status">Loading QR…</p>
      )}
      <div className="row qr-actions">
        {QR_FORMATS.map((f) => (
          <button key={f} type="button" className="ghost" disabled={busy !== null}
            onClick={() => download(f)}>
            {busy === f ? 'Downloading…' : `Download ${f.toUpperCase()}`}
          </button>
        ))}
      </div>
      {error && <p role="alert" className="error">{error}</p>}
    </div>
  )
}
