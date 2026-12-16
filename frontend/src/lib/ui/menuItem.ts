/** One action of a Menu. A plain module: tsc cannot see types exported by a .svelte file. */
export type MenuItem = {
  label: string;
  onSelect: () => void;
  /** A longer explanation, as the item's tooltip. */
  title?: string;
  danger?: boolean;
  disabled?: boolean;
};
