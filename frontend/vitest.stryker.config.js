// Vitest settings for mutation testing only (stryker.config.json). Runs the suites
// that exercise the adaptive controller directly or through the resumable upload
// engine; component tests are left out because their DOM timeouts flake when the
// instrumented build runs on a loaded machine. The long simulations get more time.
import { defineConfig, mergeConfig } from 'vitest/config';
import viteConfig from './vite.config.js';

export default defineConfig((env) =>
  mergeConfig(viteConfig(env), {
    test: {
      include: [
        'tests/lib/adaptiveUpload.test.ts',
        'tests/lib/resumableUpload.test.ts',
        'tests/store/transferStore.test.ts',
        'tests/evaluation/**/*.test.ts'
      ],
      testTimeout: 60000
    }
  })
);
