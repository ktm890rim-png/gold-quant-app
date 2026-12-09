import {expect,test} from 'bun:test';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import Dispatch from '../src/pages/Dispatch';
test('dispatch real-library seed-labelled render has all status zones and no fake curve',()=>{const html=renderToStaticMarkup(createElement(Dispatch));for(const s of ['AI DISPATCH / LIVE LAB','2026-11-23','CORE POOL / 110','HISTORICAL MATCHES','FINGERPRINT','KILL SWITCH','导出经验 JSON','等待已完成实时段'])expect(html).toContain(s);expect(html).toContain('main_M5_H1');expect(html).not.toContain('NaN');});
