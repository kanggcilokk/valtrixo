import { PageHeader } from "./PageHeader";

/** Honest placeholder for sections whose engine is scheduled for a later phase. Shows no sample data. */
export function PhaseNotice({
  title,
  phase,
  summary,
  planned,
}: {
  title: string;
  phase: number;
  summary: string;
  planned: string[];
}) {
  return (
    <section className="max-w-2xl">
      <PageHeader title={title} />
      <p className="text-md leading-relaxed">{summary}</p>
      <p className="mt-4 text-muted">
        This section is built in phase {phase} of the implementation plan. Until then it shows nothing, rather
        than sample figures that could be mistaken for real results.
      </p>
      <h2 className="heading mt-10 border-b border-rule pb-2">What it will contain</h2>
      <ul className="mt-3 space-y-1.5">
        {planned.map((item) => (
          <li key={item} className="flex gap-3">
            <span aria-hidden className="mt-2 h-px w-3 shrink-0 bg-faint" />
            <span>{item}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
