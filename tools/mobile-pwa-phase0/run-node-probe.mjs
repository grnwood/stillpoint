import { readFileSync } from 'node:fs';
import { verifyVectors } from './crypto-probe.mjs';
console.log(JSON.stringify(verifyVectors(JSON.parse(readFileSync(0, 'utf-8')))));
