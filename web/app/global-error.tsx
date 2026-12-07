"use client";

import { Button, StatePage } from "../components/primitives";
import "./globals.css";

export default function GlobalError({
  reset,
}: {
  error: Error;
  reset: () => void;
}) {
  return (
    <html lang="en">
      <body>
        <StatePage title="Something went wrong">
          <p className="text-muted">The page could not be displayed.</p>
          <Button onClick={reset} variant="primary">
            Try again
          </Button>
        </StatePage>
      </body>
    </html>
  );
}
