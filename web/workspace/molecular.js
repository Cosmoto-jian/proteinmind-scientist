(() => {
  'use strict';

  const shades = {reference: '#1e3a5f', mobile: '#c0392b'};
  const modes = ['overlay', 'reference', 'mobile'];
  const initialPitch = -.22;
  const initialYaw = .32;

  function readTrace(trace, single) {
    const count = trace?.residues?.length;
    if (!Array.isArray(trace?.residues) || count < 2 || count > (single ? 2500 : 1500) ||
        !trace.residues.every(id => typeof id === 'string' && id.length <= 32)) return null;

    const names = single ? ['reference'] : ['reference', 'mobile'];
    const coordinates = names.map(name => trace[name]);
    const validPoint = point => Array.isArray(point) && point.length === 3 &&
      point.every(value => Number.isFinite(value) && Math.abs(value) <= 100000);
    if (!coordinates.every(points => Array.isArray(points) && points.length === count &&
        points.every(validPoint))) return null;

    const all = coordinates.flat();
    const center = [0, 1, 2].map(axis => {
      const values = all.map(point => point[axis]);
      return (Math.min(...values) + Math.max(...values)) / 2;
    });
    let radius = 1;
    const layers = coordinates.map((points, index) => {
      const centered = points.map(point => point.map((value, axis) => value - center[axis]));
      for (const point of centered) radius = Math.max(radius, Math.hypot(...point));
      // A missing residue can leave a large spatial gap in a matched Cα trace.
      const connected = centered.map((b, i) => {
        if (i === 0) return false;
        const a = centered[i - 1];
        return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) <= 5.5;
      });
      return {name: names[index], points: centered, connected};
    });
    return {radius, layers};
  }

  window.createStructureViewer = function createStructureViewer(canvas) {
    const context = canvas.getContext('2d');
    const listeners = new AbortController();
    const pointers = new Map();
    let trace = null;
    let mode = 'overlay';
    let zoom = 1, pitch = initialPitch, yaw = initialYaw;
    let frame = 0;

    function draw() {
      frame = 0;
      const {width, height} = canvas.getBoundingClientRect();
      if (!context || width < 1 || height < 1) return;
      const density = Math.min(3, window.devicePixelRatio || 1);
      const pixelsWide = Math.round(width * density);
      const pixelsHigh = Math.round(height * density);
      if (canvas.width !== pixelsWide) canvas.width = pixelsWide;
      if (canvas.height !== pixelsHigh) canvas.height = pixelsHigh;
      context.setTransform(pixelsWide / width, 0, 0, pixelsHigh / height, 0, 0);
      context.clearRect(0, 0, width, height);
      if (!trace) return;

      const scale = Math.min(width, height) * .45 * zoom / trace.radius;
      const cy = Math.cos(yaw), sy = Math.sin(yaw);
      const cx = Math.cos(pitch), sx = Math.sin(pitch);
      function project([x, y, z]) {
        const depth = -x * sy + z * cy;
        return {
          x: width / 2 + (x * cy + z * sy) * scale,
          y: height / 2 - (y * cx - depth * sx) * scale,
          z: y * sx + depth * cx
        };
      }

      const marks = [];
      for (const layer of trace.layers) {
        if (mode !== 'overlay' && mode !== layer.name) continue;
        const points = layer.points.map(project);
        for (let i = 0; i < points.length; i++) {
          const b = points[i];
          if (layer.connected[i]) {
            const a = points[i - 1];
            marks.push({a, b, depth:(a.z + b.z) / 2, color:shades[layer.name]});
          } else if (!layer.connected[i + 1]) {
            marks.push({a:b, depth:b.z, color:shades[layer.name]});
          }
        }
      }

      context.lineCap = 'round';
      for (const {a, b, depth, color} of marks.sort((m, n) => m.depth - n.depth)) {
        const near = (depth / trace.radius + 1) / 2;
        context.globalAlpha = .57 + .43 * near;
        context.beginPath();
        if (b) {
          context.moveTo(a.x, a.y);
          context.lineTo(b.x, b.y);
          context.lineWidth = 1.35 + near * 1.25;
          context.strokeStyle = color;
          context.stroke();
        } else {
          context.arc(a.x, a.y, 1.7, 0, 2 * Math.PI);
          context.fillStyle = color;
          context.fill();
        }
      }
      context.globalAlpha = 1;
    }

    function schedule() {
      if (!frame && !listeners.signal.aborted && context) frame = requestAnimationFrame(draw);
    }

    function rotate(dx, dy) {
      yaw = (yaw + dx) % (2 * Math.PI);
      pitch = (pitch + dy) % (2 * Math.PI);
      schedule();
    }

    function zoomBy(factor) {
      if (!Number.isFinite(factor) || factor <= 0) return;
      zoom = Math.min(3.4, Math.max(.55, zoom * factor));
      schedule();
    }

    function reset() {
      pitch = initialPitch;
      yaw = initialYaw;
      zoom = 1;
      schedule();
    }

    const listenerOptions = {signal: listeners.signal};
    canvas.addEventListener('pointerdown', event => {
      if (!trace || event.button !== 0 || pointers.size >= 2) return;
      canvas.focus({preventScroll:true});
      canvas.setPointerCapture(event.pointerId);
      pointers.set(event.pointerId, [event.clientX, event.clientY]);
    }, listenerOptions);
    canvas.addEventListener('pointermove', event => {
      const before = pointers.get(event.pointerId);
      if (!before) return;
      const after = [event.clientX, event.clientY];
      pointers.set(event.pointerId, after);
      if (pointers.size === 1) {
        rotate((after[0] - before[0]) * .012, (after[1] - before[1]) * .012);
      } else {
        const other = [...pointers.entries()].find(([id]) => id !== event.pointerId)[1];
        const previous = Math.hypot(before[0] - other[0], before[1] - other[1]);
        const current = Math.hypot(after[0] - other[0], after[1] - other[1]);
        if (previous > 5 && current > 5) zoomBy(current / previous);
      }
    }, listenerOptions);
    for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) {
      canvas.addEventListener(name, event => pointers.delete(event.pointerId), listenerOptions);
    }
    canvas.addEventListener('keydown', event => {
      if (!trace || event.altKey || event.ctrlKey || event.metaKey) return;
      const directions = {ArrowLeft:[-.17,0], ArrowRight:[.17,0], ArrowUp:[0,-.17], ArrowDown:[0,.17]};
      if (Object.hasOwn(directions, event.key)) rotate(...directions[event.key]);
      else if (['+', '='].includes(event.key)) zoomBy(1.15);
      else if (['-', '_'].includes(event.key)) zoomBy(1 / 1.15);
      else if (event.key === 'Home') reset();
      else return;
      event.preventDefault();
    }, listenerOptions);

    const observer = new ResizeObserver(schedule);
    observer.observe(canvas);
    window.addEventListener('resize', schedule, listenerOptions);

    return {
      setTrace(value, single = false) {
        trace = context ? readTrace(value, single) : null;
        schedule();
        return trace !== null;
      },
      setMode(value) {
        if (modes.includes(value)) {
          mode = value;
          schedule();
        }
      },
      zoomBy,
      reset,
      destroy() {
        listeners.abort();
        observer.disconnect();
        cancelAnimationFrame(frame);
        for (const id of pointers.keys()) {
          if (canvas.hasPointerCapture(id)) canvas.releasePointerCapture(id);
        }
        pointers.clear();
      }
    };
  };
})();
