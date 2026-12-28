return {
    on = {
        timer = {
            'every 00:00:02'  -- iets minder vaak, met interval check in code
        }
    },

    execute = function(domoticz)
        local now = os.time()
        if domoticz.data.lastRun and now - domoticz.data.lastRun < 2 then
            return
        end
        domoticz.data.lastRun = now

        local function safe_usage(name)
            local d = domoticz.devices(name)
            if d then return d.usage or 0 end
            return 0
        end

        local function safe_delivery(name)
            local d = domoticz.devices(name)
            if d then return d.delivery or 0 end
            return 0
        end

        local vermogen1 = safe_usage('Usage L1') - safe_delivery('Delivery L1')
        local vermogen2 = safe_usage('Usage L2') - safe_delivery('Delivery L2')
        local vermogen3 = safe_usage('Usage L3') - safe_delivery('Delivery L3')

        local payload = {
            id = "0",
            src = "domoticz",
            dst = "Marstek",
            method = "EM.StatusResponse",
            code = 200,
            error = nil,
            ack = true,
            params = {
                a_act_power = vermogen1,
                b_act_power = vermogen2,
                c_act_power = vermogen3,
                total_act_power = vermogen1 + vermogen2 + vermogen3,
                status = "ok"
            }
        }

        local json = require('dkjson')
        local body = json.encode(payload)

        local function send_udp(ip)
            os.execute(string.format("echo '%s' | nc -u -w1 %s 22222", body, ip))
        end

        send_udp("192.168.1.202")  -- L1
        send_udp("192.168.1.254")  -- L2
        send_udp("192.168.1.32")   -- L3

        domoticz.log("Verzonden naar batterijen: " .. body)
    end
}
