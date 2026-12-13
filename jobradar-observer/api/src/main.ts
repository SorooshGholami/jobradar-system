import 'reflect-metadata';

import { existsSync } from 'node:fs';
import { join } from 'node:path';

import { NestFactory } from '@nestjs/core';
import type { NestExpressApplication } from '@nestjs/platform-express';
import type { NextFunction, Request, Response } from 'express';

import { AppModule } from './app.module';
import { loadSettings } from './settings';

async function bootstrap(): Promise<void> {
  const settings = loadSettings();
  const app = await NestFactory.create<NestExpressApplication>(AppModule.forRoot(settings), {
    logger: ['error', 'warn', 'log'],
  });
  app.setGlobalPrefix('api');
  app.disable('x-powered-by');
  if (existsSync(settings.webDist)) {
    // Hashed asset names, so they can be cached; index.html is always fetched fresh.
    app.useStaticAssets(settings.webDist, { index: false, maxAge: '7d', immutable: true });
    const index = join(settings.webDist, 'index.html');
    app.use((req: Request, res: Response, next: NextFunction) => {
      if (req.method !== 'GET' || req.path.startsWith('/api')) return next();
      res.setHeader('Cache-Control', 'no-cache');
      res.sendFile(index);
    });
  }
  await app.listen(settings.port, settings.host);
  console.log(`JobRadar observer on http://${settings.host}:${settings.port} (data ${settings.dataDir}, read only)`);
  // An open page keeps its live stream (SSE) open for good; a plain close would wait for it forever.
  const server = app.getHttpServer() as import('node:http').Server;
  for (const signal of ['SIGTERM', 'SIGINT'] as const) {
    process.once(signal, () => {
      server.closeAllConnections();
      void app.close().finally(() => process.exit(0));
    });
  }
}

void bootstrap();
