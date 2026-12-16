import test from 'node:test';
import assert from 'node:assert/strict';
import { Meter } from './listened.js';

const run = (...samples) => { const m = new Meter(); for (const s of samples) m.sample(...s); return m.seconds; };

test('lecture de 2 s : 2 s, pas la durée de la piste', () => assert.equal(run([0, 0, true], [1000, 1, true], [2000, 2, false]), 2));
test('une pause ne compte pas, même suivie d’un saut', () => assert.equal(run([0, 0, true], [5000, 5, false], [605000, 300, true], [607000, 302, true]), 7));
test('un saut en avant ou en arrière ne compte pas', () => assert.equal(run([0, 0, true], [1000, 500, true], [2000, 10, true], [3000, 11, true]), 2));
test('un blanc réseau ne compte pas', () => assert.equal(run([0, 0, true], [30000, 0, true], [31000, 1, true]), 1));
test('page endormie pendant la lecture : tout compte', () => assert.equal(run([0, 0, true], [240000, 240, true]), 240));
test('vitesse 2 : le temps passé, pas celui de la piste', () => assert.equal(run([0, 0, true], [10000, 20, true], [20000, 40, true]), 20));
