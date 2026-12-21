const key = 'prism.cloud.session.v1';


function sessionStore(storage) {
  // Serialize replacement and deletion so an old write cannot follow logout.
  const settings = {keychainAccessible: storage.WHEN_UNLOCKED_THIS_DEVICE_ONLY};
  let tail = Promise.resolve();
  function ordered(task) {
    const result = tail.then(task);
    tail = result.catch(() => {});
    return result;
  }
  const clear = () => storage.deleteItemAsync(key,settings);
  return {
    save(user) {
      return ordered(async () => {
        await clear();
        if (!user) return;
        const {id,device,token,expires} = user;
        await storage.setItemAsync(key,JSON.stringify({id,device,token,expires}),settings);
      });
    },
    restore(api) {
      return ordered(async () => {
        const raw = await storage.getItemAsync(key,settings);
        if (!raw) return null;
        let saved;
        try { saved = JSON.parse(raw); } catch { /* discard malformed records */ }
        if (!Number.isSafeInteger(saved?.expires) || saved.expires <= Date.now()) {
          await clear();
          return null;
        }
        try {
          const user = await api.me(saved);
          if (user.expires > saved.expires) throw Error('invalid');
          return user;
        } catch (error) {
          if (!['401','403','invalid'].includes(error.message)) throw error;
          await clear();
          return null;
        }
      });
    },
  };
}
module.exports = {sessionStore};
