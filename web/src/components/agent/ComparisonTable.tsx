import type { ProductComparison, RequirementOutcome } from "./types";

interface ComparisonTableProps {
  products: ProductComparison[];
}

const outcomeStyles: Record<RequirementOutcome, string> = {
  match: "bg-emerald-100 text-emerald-800",
  mismatch: "bg-rose-100 text-rose-800",
  contradiction: "bg-rose-100 text-rose-800",
  unverified: "bg-amber-100 text-amber-800",
};

const outcomeLabels: Record<RequirementOutcome, string> = {
  match: "დაემთხვა",
  mismatch: "არ დაემთხვა",
  contradiction: "წინააღმდეგობა",
  unverified: "დაუდასტურებელია",
};

export default function ComparisonTable({ products }: ComparisonTableProps) {
  if (products.length === 0) {
    return (
      <section className="rounded-3xl border border-slate-200 bg-white p-6 shadow-sm">
        <h2 className="text-lg font-bold text-slate-900">შედარება</h2>
        <p className="mt-2 text-sm text-slate-500">
          პროდუქტების შედარება აქ გამოჩნდება.
        </p>
      </section>
    );
  }

  return (
    <section className="rounded-3xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-4 flex items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-bold text-slate-900">პროდუქტების შედარება</h2>
          <p className="mt-1 text-sm text-slate-500">
            სათაური და სპეციფიკაციები ცალ-ცალკე მოწმდება.
          </p>
        </div>
        <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-600">
          {products.length} პროდუქტი
        </span>
      </div>

      <div className="space-y-4">
        {products.map((product, index) => (
          <article
            key={product.product_id ?? `${product.title}-${index}`}
            className="rounded-2xl border border-slate-200 p-4"
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <h3 className="font-semibold text-slate-900">
                {product.title || "უსახელო პროდუქტი"}
              </h3>
              {product.available === false && (
                <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-600">
                  მარაგში არ არის
                </span>
              )}
            </div>

            {product.must_have.length === 0 ? (
              <p className="mt-3 text-sm text-slate-500">
                სავალდებულო მოთხოვნები შედარებისთვის არ არის.
              </p>
            ) : (
              <div className="mt-3 space-y-3">
                {product.must_have.map((requirement) => (
                  <div
                    key={requirement.key}
                    className={`rounded-xl border p-3 ${
                      requirement.outcome === "contradiction"
                        ? "border-rose-300 bg-rose-50"
                        : "border-slate-100 bg-slate-50"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-sm font-semibold text-slate-800">
                        {requirement.label_ge}: {displayValue(requirement.requested_value)}
                      </p>
                      <span
                        className={`rounded-full px-3 py-1 text-xs font-bold ${
                          outcomeStyles[requirement.outcome]
                        }`}
                      >
                        {outcomeLabels[requirement.outcome]}
                      </span>
                    </div>
                    <div className="mt-2 grid gap-2 text-xs sm:grid-cols-2">
                      <p className="rounded-lg bg-white px-3 py-2 text-slate-600">
                        სათაური: {displayValue(requirement.title_value)}
                      </p>
                      <p className="rounded-lg bg-white px-3 py-2 text-slate-600">
                        სპეციფიკაცია: {displayValue(requirement.spec_value)}
                      </p>
                    </div>
                    {requirement.outcome === "contradiction" && (
                      <p className="mt-2 text-sm font-medium text-rose-800">
                        სათაური და სპეციფიკაცია ერთმანეთს ეწინააღმდეგება.
                      </p>
                    )}
                    <p className="mt-2 text-xs leading-5 text-slate-600">
                      {requirement.explanation_ge}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </article>
        ))}
      </div>
    </section>
  );
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "მითითებული არ არის";
  if (Array.isArray(value)) return value.map(displayValue).join(", ");
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}
