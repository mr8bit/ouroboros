        self.fingerprint: Optional[Dict[str, Any]] = None
        self.sessions: Dict[str, Dict[str, Any]] = {}  # domain -> {cookies, localStorage}

    def save_session(self, domain: str, page: Page) -> None:
        """Save cookies and localStorage for a domain."""
        cookies = page.context.cookies([f"https://{domain}", f"http://{domain}"])
        storage = page.evaluate("() => JSON.stringify({ localStorage: localStorage })")
        self.sessions[domain] = {
            "cookies": cookies,
            "localStorage": json.loads(storage).get("localStorage", {}),
        }