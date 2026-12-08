import { BASE_PATH, withBasePath } from "../base-path";

export function redirectProtected(
  destination: `/${string}`,
  replaceRoute: (path: string) => void,
  location: Pick<Location, "pathname" | "replace"> = window.location,
  basePath: string = BASE_PATH,
): void {
  if (location.pathname === withBasePath("/composer", basePath))
    location.replace(withBasePath(destination, basePath));
  else replaceRoute(destination);
}
