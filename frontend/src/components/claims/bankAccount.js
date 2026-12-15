// Bank details for a claim's payment: the same checks the server makes (bank_details_service),
// so the form says what's wrong before saving.

export const IFSC = /^[A-Z]{4}0[A-Z0-9]{6}$/;
const ACCOUNT = /^\d{9,18}$/;
const NAME_MAX = 100;

export const EMPTY_BANK_FORM = {
  account_holder_name: '',
  bank_name: '',
  account_number: '',
  account_number_again: '',
  ifsc: '',
  proof_ref: '',
  proof_filename: '',
};

/** Digits only: spaces and dashes typed (or pasted from a passbook) are dropped. */
export const cleanAccount = (value) => String(value || '').replace(/[\s-]/g, '');
export const cleanIfsc = (value) => String(value || '').replace(/\s/g, '').toUpperCase();
const squash = (value) => String(value || '').replace(/\s+/g, ' ').trim();

export const maskAccount = (value) => {
  const digits = cleanAccount(value);
  return digits ? `XXXXXX${digits.slice(-4)}` : '';
};

/** The bank an IFSC's first 4 letters belong to, for the commonest banks; '' otherwise. */
export const bankFromIfsc = (ifsc, banks) => (banks || {})[cleanIfsc(ifsc).slice(0, 4)] || '';

/**
 * What's wrong with the form, field by field (empty when it can be saved). The account number is
 * typed twice unless it's the one already saved (`savedAccount`).
 */
export function bankFormErrors(form, { savedAccount = '' } = {}) {
  const errors = {};
  const holder = squash(form.account_holder_name);
  if (holder.length < 2) errors.account_holder_name = "Enter the account holder's name as the bank has it";
  else if (holder.length > NAME_MAX) errors.account_holder_name = 'The name is too long';
  const bank = squash(form.bank_name);
  if (bank.length < 2) errors.bank_name = "Enter the bank's name";
  else if (bank.length > NAME_MAX) errors.bank_name = "The bank's name is too long";
  const account = cleanAccount(form.account_number);
  if (!ACCOUNT.test(account)) errors.account_number = 'Enter the account number: 9 to 18 digits';
  else if (account !== cleanAccount(savedAccount) && cleanAccount(form.account_number_again) !== account) {
    errors.account_number_again = "The account numbers don't match";
  }
  if (!IFSC.test(cleanIfsc(form.ifsc))) errors.ifsc = 'Enter the 11-character IFSC, like HDFC0001234';
  if (!form.proof_ref) errors.proof_ref = 'Attach a cancelled cheque or the passbook’s front page';
  return errors;
}

/** The form's values as the server takes them. */
export const bankPayload = (form) => ({
  account_holder_name: squash(form.account_holder_name),
  bank_name: squash(form.bank_name),
  account_number: cleanAccount(form.account_number),
  ifsc: cleanIfsc(form.ifsc),
  proof_ref: form.proof_ref,
  proof_filename: form.proof_filename || null,
});

/** Saved details (GET /me/bank-details) back into the form, for changing them (same copy kept). */
export const formFromSaved = (saved) =>
  saved
    ? {
        ...EMPTY_BANK_FORM,
        account_holder_name: saved.account_holder_name || '',
        bank_name: saved.bank_name || '',
        account_number: saved.account_number || '',
        ifsc: saved.ifsc || '',
        proof_ref: saved.proof_ref || '',
        proof_filename: saved.proof_filename || '',
      }
    : { ...EMPTY_BANK_FORM };
