import { useQuery } from "@tanstack/react-query"
import { ArrowRight, LogIn } from "lucide-react"
import { useState, type FormEvent } from "react"

import { LogoMark } from "@/components/Logo"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { api, ApiError, type User } from "@/lib/api"

export function SignInPage({ onSignedIn }: { onSignedIn: (u: User) => void }) {
  const config = useQuery({ queryKey: ["auth-config"], queryFn: api.authConfig, retry: false, staleTime: Infinity })
  const demo = config.data?.demo ?? false
  const [username, setUsername] = useState("")
  const [password, setPassword] = useState("")
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<"login" | "guest" | null>(null)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy("login")
    setError(null)
    try {
      onSignedIn(await api.login(username.trim(), password))
    } catch (err) {
      setPassword("")
      setError(
        err instanceof ApiError && err.status === 429
          ? "Too many failed attempts. Wait a few minutes and try again."
          : err instanceof ApiError && err.status === 401
            ? "Wrong username or password."
            : "Couldn't reach the server. Try again.",
      )
    } finally {
      setBusy(null)
    }
  }

  const tryDemo = async () => {
    setBusy("guest")
    setError(null)
    try {
      onSignedIn(await api.guest())
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 429
          ? "Too many demo sessions from your network. Try again in a while."
          : err instanceof ApiError && err.status === 503
            ? "The demo is starting up or busy. Try again in a minute."
            : "Couldn't start the demo. Try again.",
      )
    } finally {
      setBusy(null)
    }
  }

  return (
    <main className="app-backdrop flex min-h-dvh items-center justify-center p-4">
      <div className="w-full max-w-sm space-y-5 surface p-6 sm:p-8">
        <div className="flex items-center gap-3">
          <LogoMark size={44} className="drop-shadow-[0_8px_18px_rgb(42_85_162/0.35)]" />
          <div>
            <h1 className="text-lg font-semibold tracking-tight">{demo ? "Piggyback" : "Sign in to Piggyback"}</h1>
            <p className="text-sm text-muted-foreground">Shipment recovery console</p>
          </div>
        </div>

        {demo && (
          <section aria-label="Try the demo" className="space-y-3">
            <p className="text-sm text-muted-foreground">
              Parcels get stranded in a simulated India line-haul network. Piggyback finds them and plans their recovery onto
              trucks already running with spare room. Work the queue yourself.
            </p>
            <Button className="w-full" size="lg" onClick={tryDemo} disabled={busy !== null}>
              {busy === "guest" ? "Setting up your copy…" : "Try the demo"} <ArrowRight className="size-4" aria-hidden />
            </Button>
            <p className="text-xs text-muted-foreground">
              No account needed. You get a private copy of the scenario for {config.data?.demo_hours ?? 2} hours; nobody else
              sees your decisions.
            </p>
            <div className="flex items-center gap-3 pt-1 text-xs text-muted-foreground">
              <span className="h-px flex-1 bg-border" aria-hidden /> or sign in <span className="h-px flex-1 bg-border" aria-hidden />
            </div>
          </section>
        )}

        <form onSubmit={submit} aria-label="Sign in" className="space-y-5">
          <label className="block space-y-1.5 text-sm font-medium">
            Username
            <Input name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} required autoFocus={!demo}
              value={username} onChange={(e) => setUsername(e.target.value)} />
          </label>
          <label className="block space-y-1.5 text-sm font-medium">
            Password
            <Input name="password" type="password" autoComplete="current-password" required
              value={password} onChange={(e) => setPassword(e.target.value)} />
          </label>
          {error && <p className="text-sm text-critical" role="alert">{error}</p>}
          <Button type="submit" variant={demo ? "outline" : "default"} className="w-full" disabled={busy !== null || !username || !password}>
            <LogIn className="size-4" aria-hidden /> {busy === "login" ? "Signing in…" : "Sign in"}
          </Button>
          {!demo && (
            <p className="text-xs text-muted-foreground">
              Accounts are created by an administrator with <code className="rounded bg-muted px-1 whitespace-nowrap">python -m db user add</code>.
            </p>
          )}
        </form>
      </div>
    </main>
  )
}
