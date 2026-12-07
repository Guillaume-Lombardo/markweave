import Link from "next/link";
import { StatePage } from "../components/primitives";

export default function NotFound() {
  return (
    <StatePage title="Page not found">
      <Link className="ui-button" data-variant="primary" href="/convert">
        Back to Convert
      </Link>
    </StatePage>
  );
}
