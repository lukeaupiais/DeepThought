---
title: Overview
description: How the engine is split into a core and plugins.
sidebar:
  order: 1
---

The engine is built as a small core with plugins around it. The core owns the graph model, storage, queries and planning. Each language, framework and analysis tool is a self-contained plugin that registers what it contributes when it is loaded, so shared logic stays in the core and one plugin never depends on another.

:::note[Planned page]
This page is part of the initial site structure. Its content has not been written or ported yet.
:::
