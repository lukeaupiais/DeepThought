// package: shop.v1
// file: order.proto

import * as jspb from "google-protobuf";

export class Order extends jspb.Message {
  clearLinesList(): void;
  getLinesList(): Array<Order.Line>;
  setLinesList(value: Array<Order.Line>): void;
  addLines(value?: Order.Line, index?: number): Order.Line;

  getTotalsMap(): jspb.Map<string, number>;
  clearTotalsMap(): void;
  getStatus(): Order.StatusMap[keyof Order.StatusMap];
  setStatus(value: Order.StatusMap[keyof Order.StatusMap]): void;

  getChannel(): ChannelMap[keyof ChannelMap];
  setChannel(value: ChannelMap[keyof ChannelMap]): void;

  serializeBinary(): Uint8Array;
  toObject(includeInstance?: boolean): Order.AsObject;
}

export namespace Order {
  export class Line extends jspb.Message {
    getSku(): string;
    setSku(value: string): void;

    getKind(): Order.Line.KindMap[keyof Order.Line.KindMap];
    setKind(value: Order.Line.KindMap[keyof Order.Line.KindMap]): void;

    serializeBinary(): Uint8Array;
  }
}

export class Item extends jspb.Message {
  clearTagsList(): void;
  getTagsList(): Array<Item.Tag>;
  setTagsList(value: Array<Item.Tag>): void;
  addTags(value?: Item.Tag, index?: number): Item.Tag;

  serializeBinary(): Uint8Array;
}

export namespace Item {
  export class Tag extends jspb.Message {
    getName(): string;
    setName(value: string): void;

    serializeBinary(): Uint8Array;
  }
}

export interface ChannelMap {
  CHANNEL_UNSPECIFIED: 0;
}

export const Channel: ChannelMap;
