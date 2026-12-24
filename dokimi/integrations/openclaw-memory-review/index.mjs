// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const runner = fileURLToPath(new URL("./review.py", import.meta.url));
const descriptor = {
  name: "memory-review",
  description: "Review a selected daily note in a local workspace",
  hasSubcommands: true,
};

export default {
  id: "dokimi-memory-review",
  name: "Dokimi Memory Review",
  register(api) {
    api.registerCli(({ program }) => {
      const review = program.command(descriptor.name).description(descriptor.description);
      for (const action of ["prepare", "approve", "reject", "undo", "checkpoint"]) {
        const cmd = review.command(action).requiredOption("--workspace <path>", "Local workspace");
        if (action === "prepare") {
          cmd.requiredOption("--date <date>")
            .option("--model <name>", "Bedrock profile", "haiku")
            .option("--context-date <date...>", "Include dated notes containing prior decisions");
        }
        if (["approve", "reject", "undo"].includes(action)) {
          cmd.requiredOption("--id <id>");
        }
        cmd.action((opts) => {
          const args = [runner, opts.workspace, action];
          for (const key of ["date", "model", "id"]) {
            if (opts[key]) args.push("--" + key, opts[key]);
          }
          for (const day of opts.contextDate || []) args.push("--context-date", day);
          const child = spawnSync(process.env.DOKIMI_PYTHON || "python3", args, { stdio: "inherit" });
          if (child.error) throw child.error;
          process.exitCode = child.status ?? 1;
        });
      }
    }, { commands: [descriptor.name], descriptors: [descriptor] });
  },
};
