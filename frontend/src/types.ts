export type Role = "admin" | "member" | "readonly";
export interface User {
  id: string;
  display_name: string;
  role: Role;
  username?: string;
  is_active?: boolean;
  telegram_user_id?: number;
}
export interface Alias {
  id: string;
  alias: string;
  language?: string;
  is_default: boolean;
  is_ambiguous: boolean;
}
export interface Nutrition {
  kcal_per_100g?: string;
  protein_per_100g?: string;
  fat_per_100g?: string;
  carbs_per_100g?: string;
  fiber_per_100g?: string | null;
}
export interface Food extends Nutrition {
  id: string;
  canonical_name: string;
  name?: string;
  category: string;
  emoji: string;
  state: string;
  source: string;
  aliases?: Alias[];
  is_archived?: boolean;
  is_ambiguous?: boolean;
  [key: string]: any;
}
export interface Ingredient {
  id?: string;
  food_item_id?: string;
  raw_name?: string;
  raw_text?: string;
  mass_g: string;
  [key: string]: any;
}
export interface RecipeVersion extends Nutrition {
  id: string;
  title: string;
  version_number: number;
  status: string;
  final_weight_g: string;
  comment?: string;
  ingredients?: Ingredient[];
  family?: RecipeFamily;
  [key: string]: any;
}
export interface RecipeFamily {
  id: string;
  title: string;
  category: string;
  is_archived: boolean;
  versions?: RecipeVersion[];
  tag_names: string[];
  planning_label_names: string[];
  cover_url?: string | null;
  [key: string]: any;
}
// The page name determines the domain-specific data shape; DTOs above type shared records.
export interface PageDocument {
  schema_version: 1;
  page: string;
  data: Record<string, any>;
  user: User | null;
  csrf_token: string | null;
  capabilities: Record<string, boolean>;
}
export interface RedirectResult {
  redirect: string;
}
export const canEdit = (document: PageDocument) =>
  document.user?.role === "admin" || document.user?.role === "member";
