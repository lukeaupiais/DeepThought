import { fetchItem, Item } from "./api";

export async function showItem(id: string): Promise<string> {
  const item: Item = await fetchItem(id);
  return `${item.name}: ${item.price}`;
}
