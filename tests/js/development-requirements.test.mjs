// SPDX-FileCopyrightText: 2026 Mindstep Corporation
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import semver from 'semver';

test('every declared Node version is accepted by the locked development dependencies', () => {
  const manifest = JSON.parse(readFileSync(new URL('../../package.json', import.meta.url), 'utf8'));
  const lock = JSON.parse(readFileSync(new URL('../../package-lock.json', import.meta.url), 'utf8'));
  const declared = manifest.engines.node;
  assert.equal(lock.packages[''].engines.node, declared);
  for (const [location, dependency] of Object.entries(lock.packages)) {
    const required = dependency.engines?.node;
    if (!location || !required) continue;
    assert(semver.subset(declared, required), `${location} requires Node ${required}, project declares ${declared}`);
  }
});
