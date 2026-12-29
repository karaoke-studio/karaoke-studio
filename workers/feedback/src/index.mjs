import page from './form.html';
import verification from './verify.html';
import { createWorker } from './worker.mjs';

export default createWorker({ page, verification });
