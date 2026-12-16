export interface Item {
  id: string;
  name: string;
  price: number;
}

export async function fetchItem(id: string): Promise<Item> {
  const res = await fetch(`/items/${id}`);
  return (await res.json()) as Item;
}
