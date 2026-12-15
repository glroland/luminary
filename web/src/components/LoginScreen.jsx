import { useEffect } from "react";
import { useAuth } from "../auth.jsx";
import Logo from "./Logo.jsx";
import LoginForm from "./LoginForm.jsx";

// Shown instead of the app when sign-in is required (auth on, guest mode
// off, no session). With single sign-on there is nothing to choose, so go
// straight to the identity provider; the button stays as a fallback while
// the redirect happens.
export default function LoginScreen() {
  const { methods, loginWithSso } = useAuth();
  const sso = methods.includes("oidc");

  useEffect(() => {
    if (sso) loginWithSso();
  }, [sso, loginWithSso]);

  return (
    <div className="login-screen">
      <div className="login-card">
        <Logo />
        <h1 className="login-title">{sso ? "Redirecting to sign in…" : "Sign in"}</h1>
        <LoginForm />
      </div>
    </div>
  );
}
