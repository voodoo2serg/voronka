import type { NextConfig } from 'next';

const basePath = process.env.PORTAL_BASE || '/crm';

const config: NextConfig = {
  output: 'export',
  basePath,
  trailingSlash: true,
  images: { unoptimized: true },
  // Windows desktop can deny child-process creation; keep build checks in threads.
  experimental: { cpus: 1, workerThreads: process.platform === 'win32', webpackBuildWorker: process.platform !== 'win32' },
  env: {
    NEXT_PUBLIC_PORTAL: process.env.NEXT_PUBLIC_PORTAL || 'crm',
  },
};

export default config;
