const PLAIN = /^(\d+\.?|\d*\.\d{1,2})$/;
const DOT = /^[1-9]\d{0,2}(,\d{3})+(\.\d{1,2})?$/;
const COMMA = /^(\d+|[1-9]\d{0,2}(\.\d{3})+),\d{1,2}$/;

/**
 * An amount someone typed: "12.50", "12,50", "$1,250", "1.250,50".
 * null when it could mean two things ("1,2,50", "1.250"): asking beats guessing.
 */
export function parseMoney(text: string): number | null {
  const [, minus, amount] = text.trim().match(/^(-?)\s*\$?\s*(.*)$/)!;
  const plain = PLAIN.test(amount) ? amount
    : DOT.test(amount) ? amount.replace(/,/g, "")
      : COMMA.test(amount) ? amount.replace(/\./g, "").replace(",", ".")
        : null;
  return plain === null ? null : Number(plain) * (minus ? -1 : 1);
}
