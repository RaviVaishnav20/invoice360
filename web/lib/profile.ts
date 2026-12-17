/** Choices for the profile form. Must match `api/app/profile.py`. */
export const CURRENCIES = ["AED", "INR", "USD", "EUR", "GBP", "SAR"] as const;

export const COUNTRIES = [
  { code: "AE", label: "United Arab Emirates" },
  { code: "IN", label: "India" },
] as const;

/** Must match MIN_PASSWORD_LENGTH in `api/app/auth/passwords.py`. */
export const MIN_PASSWORD_LENGTH = 10;

/** A problem with a new password and its confirmation, or null if they're fine. */
export function newPasswordProblem(password: string, confirm?: string): string | null {
  if (password.length < MIN_PASSWORD_LENGTH) {
    return `Use at least ${MIN_PASSWORD_LENGTH} characters.`;
  }
  if (confirm !== undefined && password !== confirm) return "The passwords don't match.";
  return null;
}

const ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789";

/** A random temporary password, easy to read out (no 0/O, 1/l/I). */
export function generatePassword(length = 14): string {
  const bytes = new Uint32Array(length);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (n) => ALPHABET[n % ALPHABET.length]).join("");
}
