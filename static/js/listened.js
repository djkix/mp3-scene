// Temps réellement écouté d'une piste, en secondes. Entre deux relevés, le plus petit du temps passé et de l'avance dans
// la piste : une pause ou un blanc réseau (la piste n'avance pas) et un saut en avant (le temps ne passe pas) ne comptent
// pas, une page endormie par le téléphone pendant que le son continue, si.
export class Meter {
  seconds = 0;
  last = null;

  // now : horloge en ms ; pos : position dans la piste ; on : en lecture ; rate : vitesse de lecture
  sample(now, pos, on, rate = 1) {
    if (this.last?.on) this.seconds += Math.max(0, Math.min((now - this.last.now) / 1000, (pos - this.last.pos) / rate));
    this.last = { now, pos, on };
  }
}
