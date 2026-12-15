import { useEffect, useState } from 'react';

import { reimbursementApi } from '../../services/reimbursementApi';

/** City names matching what's typed (for a <datalist>), looked up 200 ms after typing stops. */
export default function useCitySuggestions(query) {
  const [options, setOptions] = useState([]);
  useEffect(() => {
    let cancelled = false;
    const t = setTimeout(async () => {
      if (!query.trim()) {
        setOptions([]);
        return;
      }
      try {
        const r = await reimbursementApi.travelCitySuggestions(query, 40);
        if (!cancelled) setOptions(r.data || []);
      } catch {
        if (!cancelled) setOptions([]);
      }
    }, 200);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [query]);
  return options;
}
