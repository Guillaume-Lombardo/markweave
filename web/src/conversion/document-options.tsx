import type { DocumentOptions, PdfProfile } from "../api/generated/types.gen";

const BOOLEAN_OPTIONS = [
  ["toc", "Table of contents"],
  ["number_sections", "Number sections"],
] as const;

const PDF_PROFILES = {
  standard: "Standard PDF",
  "pdf-a-2b": "PDF/A-2b",
  tagged: "Tagged PDF",
} satisfies Record<PdfProfile, string>;

function optionalPdfProfile(
  value: FormDataEntryValue | null,
): PdfProfile | undefined {
  if (typeof value === "string" && Object.hasOwn(PDF_PROFILES, value)) {
    return value as PdfProfile;
  }
  return undefined;
}

export function appendDocumentOptions(
  form: FormData,
  options: DocumentOptions | undefined,
): void {
  for (const [key, value] of Object.entries(options ?? {})) {
    if (value != null) form.append(key, String(value));
  }
}

function optionalBoolean(
  value: FormDataEntryValue | null,
): boolean | undefined {
  if (value === "true") return true;
  if (value === "false") return false;
  return undefined;
}

export function readDocumentOptions(form: FormData): DocumentOptions {
  const depth = form.get("toc_depth");
  return {
    toc: optionalBoolean(form.get("toc")),
    toc_depth: depth ? Number(depth) : undefined,
    number_sections: optionalBoolean(form.get("number_sections")),
    pdf_profile: optionalPdfProfile(form.get("pdf_profile")),
  };
}

export function DocumentOptionFields({
  options,
  disabled,
  inheritLabel,
  legendClassName = "mb-2 text-sm font-medium",
  onChange,
  showPdfProfile = true,
}: {
  options?: DocumentOptions;
  disabled: boolean;
  inheritLabel: string;
  legendClassName?: string;
  onChange?: (options: DocumentOptions) => void;
  showPdfProfile?: boolean;
}) {
  const selection = (
    value: boolean | number | PdfProfile | null | undefined,
  ) =>
    onChange
      ? { value: value == null ? "" : String(value) }
      : { defaultValue: value == null ? "" : String(value) };
  return (
    <fieldset className="grid gap-5" disabled={disabled}>
      <legend className={legendClassName}>Document structure</legend>
      {BOOLEAN_OPTIONS.map(([name, label]) => (
        <label className="grid gap-1" key={name}>
          {label}
          <select
            name={name}
            {...selection(options?.[name])}
            onChange={(event) =>
              onChange?.({
                ...options,
                [name]: optionalBoolean(event.target.value),
              })
            }
          >
            <option value="">{inheritLabel}</option>
            <option value="true">On</option>
            <option value="false">Off</option>
          </select>
        </label>
      ))}
      <label className="grid gap-1">
        Table of contents depth
        <select
          name="toc_depth"
          {...selection(options?.toc_depth)}
          onChange={(event) =>
            onChange?.({
              ...options,
              toc_depth: event.target.value
                ? Number(event.target.value)
                : undefined,
            })
          }
        >
          <option value="">{inheritLabel}</option>
          {[1, 2, 3, 4, 5, 6].map((depth) => (
            <option key={depth} value={depth}>
              {depth}
            </option>
          ))}
        </select>
      </label>
      {showPdfProfile && (
        <label className="grid gap-1">
          PDF output
          <select
            name="pdf_profile"
            {...selection(options?.pdf_profile)}
            onChange={(event) =>
              onChange?.({
                ...options,
                pdf_profile: optionalPdfProfile(event.target.value),
              })
            }
          >
            <option value="">{inheritLabel}</option>
            {Object.entries(PDF_PROFILES).map(([profile, label]) => (
              <option key={profile} value={profile}>
                {label}
              </option>
            ))}
          </select>
        </label>
      )}
    </fieldset>
  );
}
