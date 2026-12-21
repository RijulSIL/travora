/** "₹4,250.00" for a fare in rupees; empty when there's no number. Its own file so screens that
 * only show a fare don't pull in the whole agent chat (Conversation.jsx). */
export const fareText = (n) =>
  typeof n === 'number' ? `₹${n.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : '';
