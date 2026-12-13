import { dirname, join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';

import { Module, type DynamicModule } from '@nestjs/common';

import { ApiController } from './api.controller';
import { ApplyService } from './apply/apply.service';
import { ASK_PARTS, AskService, defaultAskParts } from './ask/ask.service';
import { QUESTION_STORE, QuestionStore } from './ask/question-store';
import { TELEGRAM_PARTS, TelegramService } from './ask/telegram.service';
import { CLOCK, ObserverService } from './observer.service';
import { SEARCH_PARTS, SearchService, defaultSearchParts } from './search/search.service';
import { SETTINGS, type Settings } from './settings';

@Module({})
export class AppModule {
  static forRoot(settings: Settings): DynamicModule {
    return {
      module: AppModule,
      controllers: [ApiController],
      providers: [
        { provide: SETTINGS, useValue: settings },
        { provide: CLOCK, useValue: () => new Date() },
        { provide: SEARCH_PARTS, useValue: defaultSearchParts(settings) },
        { provide: ASK_PARTS, useValue: defaultAskParts() },
        { provide: QUESTION_STORE, useValue: new QuestionStore(join(settings.observerDataDir, 'questions.db')) },
        {
          provide: TELEGRAM_PARTS,
          useValue: {
            run: true,
            fetch: (input: string | URL | Request, init?: RequestInit) => fetch(input, init),
            tokenPath: join(dirname(settings.observerConfigPath), 'telegram.env'),
            offsetPath: join(settings.observerDataDir, 'telegram-offset.json'),
            sleep: (ms: number) => sleep(ms, undefined, { ref: false }),
          },
        },
        ObserverService,
        SearchService,
        AskService,
        ApplyService,
        TelegramService,
      ],
    };
  }
}
