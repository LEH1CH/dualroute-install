# Доступ к пакетам DualRoute

## Что получает друг

Для текущего установщика выпустите **отдельный fine-grained personal access token на человека или роутер**.
Выберите ровно один закрытый репозиторий `LEH1CH/dualroute-packages` и право **Contents → Read-only**.
GitHub даёт этому токену чтение релизов, вложений и файлов выбранного репозитория. Именно поэтому пакеты
хранятся отдельно от закрытого репозитория исходников `LEH1CH/dualroute-openwrt`. Скачивание релизов здесь
идёт через GitHub Releases. Разрешение **Packages** для реестра GitHub Packages оставьте выключенным.
[Права для загрузки вложений релиза](https://docs.github.com/en/rest/releases/assets#get-a-release-asset).

Токен привязан к аккаунту владельца. Тот, у кого есть строка токена, может использовать её до отзыва или
истечения срока. Предпочтительно, чтобы владелец сам ввёл токен при установке. Администратор роутера всё равно
сможет прочитать сохранённый токен, поэтому этот способ подходит для устройств и людей, которым вы доверяете.
Для выдачи доступа через отдельные учётные записи или длительной раздачи GitHub рекомендует GitHub App. Это
отдельная схема доступа от той, которую использует текущий установщик DualRoute.
[Рекомендации GitHub по учётным данным](https://docs.github.com/en/rest/authentication/keeping-your-api-credentials-secure).

## Как выпустить токен

1. Войдите в GitHub под `LEH1CH` и откройте [создание fine-grained токена](https://github.com/settings/personal-access-tokens/new).
   Этот экран также доступен через **Settings → Developer settings → Personal access tokens → Fine-grained tokens
   → Generate new token**.
2. В **Token name** укажите, чей это доступ и для какого роутера, например `dualroute-alex-ax3000t`. Для каждого
   устройства можно завести свой токен, чтобы отзывать доступ по отдельности. В **Expiration** выберите ограниченный
   срок. Для обычной установки с последующими обновлениями удобно начать с 90 дней, если такой срок подходит.
3. В **Resource owner** выберите **LEH1CH**. В **Repository access** выберите **Only select repositories**.
   В списке **Selected repositories** отметьте только **dualroute-packages**.
4. В **Permissions → Repository permissions** добавьте **Contents → Read-only**. GitHub также добавляет
   **Metadata → Read-only**. Остальные разрешения оставьте без доступа. Перед выпуском ещё раз проверьте, что в списке
   один репозиторий и ни одного права на запись.
5. Нажмите **Generate token** и скопируйте строку `github_pat_…` со страницы результата. Запишите в менеджере
   паролей имя токена, получателя, устройство и дату окончания. По этому имени вы найдёте его для отзыва.
   [Создание и удаление токенов в GitHub](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token).

## Как проверить права перед установкой

Проверьте выбранный репозиторий и разрешения на странице токена. При желании проверьте их через API с Windows.
Этот блок PowerShell запросит токен скрытым вводом, покажет тег стабильного релиза и проверит, что закрытый
репозиторий исходников с этим токеном недоступен. Команды GitHub используют сам токен и не зависят от того,
под каким аккаунтом открыт браузер.

```powershell
$secret = Read-Host 'Токен доступа к пакетам DualRoute' -AsSecureString
$headers = @{
    Authorization = 'Bearer ' + [pscredential]::new('dualroute', $secret).GetNetworkCredential().Password
    Accept = 'application/vnd.github+json'
}
try {
    $release = Invoke-RestMethod 'https://api.github.com/repos/LEH1CH/dualroute-packages/releases/latest' `
        -Headers $headers -MaximumRedirection 0 -ErrorAction Stop
    "Релиз пакетов: $($release.tag_name)"

    $sourceAccessible = $true
    try {
        Invoke-RestMethod 'https://api.github.com/repos/LEH1CH/dualroute-openwrt' `
            -Headers $headers -MaximumRedirection 0 -ErrorAction Stop | Out-Null
    } catch {
        if ([int]$_.Exception.Response.StatusCode -ne 404) { throw }
        $sourceAccessible = $false
    }
    if ($sourceAccessible) { throw 'У токена есть доступ к исходникам. Проверьте выбранные репозитории.' }
    'Исходники недоступны этому токену'
} finally {
    $headers.Clear()
    $secret.Dispose()
}
```

Такой запрос проверяет доступ к стабильному релизу и к репозиторию исходников. Список разрешений и выбранных
репозиториев на GitHub остаётся основной проверкой объёма доступа.
[Почему GitHub возвращает 404 для приватных ресурсов](https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api#404-not-found-for-an-existing-resource).

## Как использовать при установке

Если друг ставит DualRoute сам, передайте ему только этот отдельный токен через защищённую ссылку менеджера
паролей. Храните токен как пароль. Значение токена не должно попасть в команду, скриншот, общий чат или репозиторий.
Пароль `root` роутера друг вводит у себя. Для скачивания пакетов достаточно токена, вход друга в GitHub не требуется.
[Правила хранения учётных данных GitHub](https://docs.github.com/en/rest/authentication/keeping-your-api-credentials-secure#store-your-authentication-credentials-securely).

1. Подключите ПК кабелем к LAN роутера. На Windows откройте PowerShell и выполните команду ниже.

   ```powershell
   irm https://raw.githubusercontent.com/LEH1CH/dualroute-install/main/install.ps1 | iex
   ```

2. Укажите адрес роутера, введите пароль `root` по запросу SSH и вставьте `github_pat_…` в поле токена. Для
   OpenWrt 24.10 установщик отдельно запросит подтверждение прошивки с сохранением настроек.
3. После установки откройте **LuCI → Службы → DualRoute → Обновления → Проверить**. Если свежих выпусков нет,
   сообщение **«Установлена последняя версия»** тоже означает, что проверка прошла.

Установщик сохраняет токен в `/etc/dualroute/packages.token` с правами `600`, откуда DualRoute берёт доступ к
релизам. Надпись о настроенном доступе в LuCI означает, что токен сохранён. Его права проверяет кнопка «Проверить».
Системные архивы настроек роутера могут содержать этот файл вместе с другими секретами. Храните такие архивы у себя.
[Инструкция по установке](https://github.com/LEH1CH/dualroute-install).

## Как заменить токен на установленном роутере

Для плановой замены выпустите новый токен с теми же правами, установите его на роутер и проверьте **Обновления →
Проверить**. После успешной проверки удалите старый токен на GitHub. При подозрении на утечку удалите старый токен
сразу, затем выдайте новый.

Для замены без установки пакетов откройте PowerShell на компьютере с SSH-клиентом. Подставьте адрес своего
роутера, если он отличается от `192.168.1.1`. Команда передаёт новый токен только по SSH через стандартный ввод.

```powershell
$secret = Read-Host 'Новый токен доступа к пакетам DualRoute' -AsSecureString
$packageToken = [pscredential]::new('dualroute', $secret).GetNetworkCredential().Password
try {
    $reply = $packageToken | ssh root@192.168.1.1 'ucode /usr/share/dualroute/update.uc pkg-token'
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось сохранить токен на роутере по SSH' }
    $result = $reply | ConvertFrom-Json -ErrorAction Stop
    if ($result.error) { throw $result.error }
    'Токен сохранён. Проверьте обновления в LuCI.'
} finally {
    Remove-Variable packageToken -ErrorAction SilentlyContinue
    $secret.Dispose()
}
```

На роутере, которому не требуется обновление OpenWrt, можно также снова запустить публичную Windows-команду
и ввести новый токен. Она заново установит пакеты из стабильного канала. Если нужно сохранить текущую версию
DualRoute, используйте замену токена через SSH.

## Как отозвать доступ

Откройте [Fine-grained tokens](https://github.com/settings/personal-access-tokens), найдите токен по имени и выберите
**Delete**. Все устройства и копии, которые используют этот токен, потеряют возможность скачивать новые
релизы DualRoute. Устройства с отдельными токенами продолжат получать обновления. Установленный DualRoute и его
настройки продолжат работать, а уже скачанные файлы останутся у получателя.
[Удаление токена в GitHub](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#deleting-a-personal-access-token).

## Если доступ не работает

| Что видно | Что проверить |
|---|---|
| `401` | Срок действия токена, отзыв и полноту скопированной строки `github_pat_…`. |
| `403` или `429` | Права токена и лимит запросов GitHub. При превышении лимита повторите попытку позже. |
| `404` при проверке релиза пакетов | Владелец ресурса `LEH1CH`, выбранный `dualroute-packages`, право `Contents → Read-only` и наличие стабильного релиза. |
| Токен принят командой SSH, но LuCI сообщает об ошибке | SSH-команда сохраняет токен. Проверка доступа происходит при запросе релиза. Проверьте новый токен через API и повторите **Обновления → Проверить**. |
| В выпадающем списке нет `dualroute-packages` | Откройте форму из аккаунта `LEH1CH` и выберите его в **Resource owner**. |

[Разбор HTTP-ошибок GitHub API](https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api).
